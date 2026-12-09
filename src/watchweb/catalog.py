"""Discover for movies & series: what to watch, from an outside catalog rather than from one streaming source.

Two catalogs, both free with the viewer's own key; neither is needed (without one, Discover shows MovieBox's
front page, as before):
* Trakt (preferred): a Client ID from an API app at trakt.tv/oauth/applications (an account and a verified
  GitHub login; no phone or address). Lists come with posters (`extended=full`). Trakt asks apps to cache its
  images on their server: they go through the image proxy, which does.
* TMDB: an API Read Access Token or v3 API key (its sign-up form asks for more personal details). Adds rows per
  streaming service in India. Film pages use this key too.

Keys entered on the website stay on this PC: data\\web\\trakt.json and data\\web\\tmdb.json (local data, never in
the repository). config\\metadata.toml / WATCHTRACKER_TMDB_* still work for TMDB and win. Lists are cached for
6 h in the metadata cache, so a page view usually costs the catalog nothing.

A title found here is played by searching the viewer's sources for it (FindPage): the catalog only says what
exists and how it is rated.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

from .metadata import MetadataError, MetadataService, Stale

log = logging.getLogger(__name__)

LIST_TTL_S = 6 * 3600
REGION = "IN"
# TMDB streaming-service rows, by TMDB's provider name in India (ids are looked up, they change).
SERVICES = (("Netflix", ("netflix",)), ("Prime Video", ("amazon prime video",)),
            ("JioHotstar", ("jiohotstar", "hotstar", "disney plus hotstar")))
TMDB_TOKEN_RE = re.compile(r"^eyJ[A-Za-z0-9._-]{100,1000}$")   # v4 read access token (a JWT)
TMDB_KEY_RE = re.compile(r"^[0-9a-f]{32}$")                    # v3 API key
TRAKT_ID_RE = re.compile(r"^[0-9a-f]{64}$")                    # Trakt app Client ID
TRAKT = "https://api.trakt.tv"


class CatalogError(Exception):
    def __init__(self, message: str, status: int = 409, code: str = "catalog"):
        super().__init__(message)
        self.status, self.code = status, code


class Catalog:
    def __init__(self, meta: MetadataService, data_dir: Path):
        self.meta = meta
        self.tmdb_file = data_dir / "tmdb.json"
        self.trakt_file = data_dir / "trakt.json"
        self.trakt_id: str | None = None
        self._tmdb_saved = False            # the TMDB key came from the page (so the page may remove it)
        self._load_saved()

    # ------------------------------------------------------------ keys
    @staticmethod
    def _read(path: Path) -> dict:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load_saved(self) -> None:
        cid = self._read(self.trakt_file).get("client_id")
        if isinstance(cid, str) and TRAKT_ID_RE.match(cid):
            self.trakt_id = cid
        if self.meta.keys.tmdb:
            return
        saved = self._read(self.tmdb_file)
        tok, key = saved.get("read_token"), saved.get("api_key")
        if isinstance(tok, str) and TMDB_TOKEN_RE.match(tok):
            self.meta.keys.tmdb_token, self._tmdb_saved = tok, True
        elif isinstance(key, str) and TMDB_KEY_RE.match(key):
            self.meta.keys.tmdb_key, self._tmdb_saved = key, True

    @property
    def source(self) -> str | None:
        """The catalog Discover uses: Trakt when it has a key, else TMDB, else none (MovieBox's front page)."""
        return "trakt" if self.trakt_id else "tmdb" if self.meta.keys.tmdb else None

    def sources(self) -> list[str]:
        """Catalogs with a key, preferred first."""
        return [s for s, ok in (("trakt", bool(self.trakt_id)), ("tmdb", self.meta.keys.tmdb)) if ok]

    def _pick(self, source: str | None) -> str:
        if source in self.sources():
            return source
        if source:
            raise CatalogError(f"{source} is not connected", 409, "no_key")
        if not self.source:
            raise CatalogError("Add a catalog key first", 409, "no_key")
        return self.source

    @property
    def configured(self) -> bool:
        return self.source is not None

    def status(self) -> dict:
        return {"source": self.source, "sources": self.sources(), "trakt": bool(self.trakt_id), "tmdb": bool(self.meta.keys.tmdb),
                "tmdb_removable": self._tmdb_saved}

    def set_key(self, value: str) -> dict:
        """A Trakt Client ID or a TMDB token / key: checked against the service, then kept on this PC."""
        value = (value or "").strip()
        if TRAKT_ID_RE.match(value):
            old, self.trakt_id = self.trakt_id, value
            try:
                self._trakt("/movies/trending", limit=1)
            except MetadataError as e:
                self.trakt_id = old
                raise CatalogError(f"Trakt did not accept that Client ID ({e})", 400, "bad_key") from None
            self._write(self.trakt_file, {"client_id": value})
            log.info("catalog: Trakt Client ID saved")
            return self.status()
        if TMDB_TOKEN_RE.match(value):
            field = "read_token"
        elif TMDB_KEY_RE.match(value):
            field = "api_key"
        else:
            raise CatalogError("That is neither a Trakt Client ID (64 letters and digits) nor a TMDB token "
                               "(starts with eyJ) or key", 400, "bad_key")
        keys = self.meta.keys
        old = (keys.tmdb_token, keys.tmdb_key)
        keys.tmdb_token, keys.tmdb_key = (value, None) if field == "read_token" else (None, value)
        try:
            self.meta._tmdb("/configuration")
        except LookupError:
            pass
        except MetadataError as e:
            keys.tmdb_token, keys.tmdb_key = old
            raise CatalogError(f"TMDB did not accept it ({e})", 400, "bad_key") from None
        self._write(self.tmdb_file, {field: value})
        self._tmdb_saved = True
        log.info("catalog: TMDB key saved")
        return self.status()

    def remove(self, which: str) -> dict:
        if which == "trakt":
            self.trakt_id = None
            self.trakt_file.unlink(missing_ok=True)
        elif which == "tmdb" and self._tmdb_saved:
            self.meta.keys.tmdb_token = self.meta.keys.tmdb_key = None
            self._tmdb_saved = False
            self.tmdb_file.unlink(missing_ok=True)
        else:
            raise CatalogError("that key was not added on this page (config\\metadata.toml)", 409, "not_removable")
        log.info("catalog: %s key removed", which)
        return self.status()

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    # ------------------------------------------------------------ fetching
    def _cached(self, kind: str, key: str, fetch):
        def once_more():
            # A dropped connection (some Indian ISPs reset a share of TMDB's requests) is retried once at once,
            # rather than leaving the row out for the 15 min a failure is remembered.
            try:
                return fetch()
            except MetadataError as e:
                if not str(e).startswith("network"):
                    raise
                time.sleep(0.5)
                return fetch()
        try:
            return self.meta.cached(kind, f"cat:{key}", once_more, ttl=LIST_TTL_S)
        except Stale as s:
            if s.value is not None:
                return s.value
            raise CatalogError(f"{'Trakt' if kind == 'trakt' else 'TMDB'}: {s.error}", 502, "catalog_failed") from None

    def _trakt(self, path: str, **params):
        headers = {"trakt-api-version": "2", "trakt-api-key": self.trakt_id or "", "Content-Type": "application/json"}
        return self.meta._json(f"{TRAKT}{path}?" + urllib.parse.urlencode(params), headers)

    def _trakt_list(self, key: str, path: str, **params) -> list:
        return self._cached("trakt", key, lambda: self._trakt(path, extended="full", limit=20, **params)) or []

    def _tmdb_get(self, key: str, path: str, **params) -> dict:
        return self._cached("tmdb", key, lambda: self.meta._tmdb(path, **params)) or {}

    # ------------------------------------------------------------ items
    def _poster(self, url: str | None) -> str | None:
        if not url:
            return None
        return self.meta.images.register(url if url.startswith("https://") else "https://" + url.lstrip("/"))

    def _trakt_item(self, entry: dict) -> dict | None:
        """One title from a Trakt answer: a bare movie / show, or wrapped ({"watchers": n, "movie": {...}})."""
        if "movie" in entry or "show" in entry:
            kind = "movie" if isinstance(entry.get("movie"), dict) else "series"
            obj = entry.get("movie") if kind == "movie" else entry.get("show")
        else:
            kind, obj = ("series" if "aired_episodes" in entry or "network" in entry else "movie"), entry
        if not isinstance(obj, dict) or not obj.get("title"):
            return None
        ids = obj.get("ids") or {}
        posters = ((obj.get("images") or {}).get("poster")) or []
        rating, votes = obj.get("rating"), obj.get("votes") or 0
        return {"id": f"trakt:{ids.get('trakt')}", "type": kind, "title": obj["title"],
                "year": str(obj["year"]) if obj.get("year") else None,
                "rating": round(rating, 1) if rating and votes >= 20 else None,
                "poster": self._poster(posters[0] if posters else None),
                "overview": (obj.get("overview") or "")[:400] or None}

    def _trakt_items(self, data: list) -> list[dict]:
        return [x for x in (self._trakt_item(e) for e in data if isinstance(e, dict)) if x]

    def _tmdb_item(self, r: dict, kind: str | None = None) -> dict | None:
        kind = kind or {"movie": "movie", "tv": "series"}.get(r.get("media_type") or "")
        if kind not in ("movie", "series") or not r.get("id"):
            return None
        title = r.get("title") if kind == "movie" else r.get("name")
        when = r.get("release_date") if kind == "movie" else r.get("first_air_date")
        poster = r.get("poster_path")
        return {"id": f"tmdb:{kind}:{r['id']}", "type": kind,
                "title": title or r.get("original_title") or r.get("original_name"),
                "year": when[:4] if isinstance(when, str) and len(when) >= 4 else None,
                "rating": round(r["vote_average"], 1) if r.get("vote_count", 0) >= 20 and r.get("vote_average") else None,
                "poster": self._poster(f"https://image.tmdb.org/t/p/w342{poster}") if poster else None,
                "overview": (r.get("overview") or "")[:400] or None}

    def _tmdb_items(self, data: dict, kind: str | None = None, n: int = 20) -> list[dict]:
        out = [self._tmdb_item(r, kind) for r in (data.get("results") or [])]
        return [x for x in out if x and x["title"]][:n]

    # ------------------------------------------------------------ pages
    def home(self, source: str | None = None) -> dict:
        source = self._pick(source)
        rows = self._trakt_rows() if source == "trakt" else self._tmdb_rows()
        out = []
        for rid, title, fetch in rows:
            try:
                items = fetch()
            except CatalogError as e:
                log.info("catalog row %s: %s", rid, e)
                continue
            if items:
                out.append({"id": rid, "title": title, "items": items})
        if not out:
            raise CatalogError("The catalog did not answer; try again in a minute", 502, "catalog_failed")
        return {"source": source, "rows": out}

    def _trakt_rows(self):
        t = self._trakt_list
        return [
            ("movies", "Trending movies", lambda: self._trakt_items(t("m-trending", "/movies/trending"))),
            ("in-movies", "Trending Indian films", lambda: self._trakt_items(t("m-trending-in", "/movies/trending", countries="in"))),
            ("shows", "Trending series", lambda: self._trakt_items(t("s-trending", "/shows/trending"))),
            ("in-shows", "Trending Indian series", lambda: self._trakt_items(t("s-trending-in", "/shows/trending", countries="in"))),
            ("anticipated", "Most anticipated", lambda: self._trakt_items(t("m-anticipated", "/movies/anticipated"))),
            ("popular", "All-time popular", lambda: self._trakt_items(t("m-popular", "/movies/popular"))),
        ]

    def _tmdb_rows(self):
        today = date.today()
        recent = (today - timedelta(days=75)).isoformat()
        g = self._tmdb_get
        rows = [("trending", "Trending this week", lambda: self._tmdb_items(g("trending", "/trending/all/week"))),
                ("india", "New Indian films", lambda: self._tmdb_items(g(
                    f"india:{today.isoformat()}", "/discover/movie", region=REGION, with_origin_country=REGION,
                    sort_by="popularity.desc",
                    **{"primary_release_date.gte": recent, "primary_release_date.lte": today.isoformat()}), "movie"))]
        try:
            data = g("providers-in", "/watch/providers/movie", watch_region=REGION)
            names = {(p.get("provider_name") or "").lower(): p.get("provider_id") for p in data.get("results") or []}
        except CatalogError:
            names = {}
        for label, wanted in SERVICES:
            pid = next((names[n] for n in wanted if names.get(n)), None)
            if not pid:
                continue

            def fetch(pid=pid):
                movies = self._tmdb_items(g(f"svc-m:{pid}", "/discover/movie", watch_region=REGION,
                                            with_watch_providers=pid, sort_by="popularity.desc"), "movie", 12)
                shows = self._tmdb_items(g(f"svc-t:{pid}", "/discover/tv", watch_region=REGION,
                                           with_watch_providers=pid, sort_by="popularity.desc"), "series", 12)
                return [x for pair in zip(movies, shows) for x in pair] + movies[len(shows):] + shows[len(movies):]
            rows.append((f"svc-{pid}", f"Popular on {label}", fetch))
        rows.append(("series", "Popular series", lambda: self._tmdb_items(g("tv-popular", "/trending/tv/week"), "series")))
        rows.append(("top", "Top rated films", lambda: self._tmdb_items(g("top", "/movie/top_rated"), "movie")))
        return rows

    def search(self, q: str, source: str | None = None) -> dict:
        q = q.strip()[:100]
        if not q:
            return {"items": []}
        source = self._pick(source)
        if source == "trakt":
            data = self._cached("trakt", f"search:{q.lower()}",
                                lambda: self._trakt("/search/movie,show", query=q, extended="full", limit=40)) or []
            return {"items": self._trakt_items(data)}
        data = self._tmdb_get(f"search:{q.lower()}", "/search/multi", query=q, include_adult="false")
        return {"items": self._tmdb_items(data, None, 40)}
