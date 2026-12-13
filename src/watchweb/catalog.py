"""Discover for movies & series: what to watch, from an outside catalog rather than from one streaming source.

Two catalogs, both free with the viewer's own key; neither is needed (without one, Discover shows MovieBox's
front page, as before):
* Trakt (preferred): a Client ID from an API app at trakt.tv/oauth/applications (an account and a verified
  GitHub login; no phone or address). Lists come with posters (`extended=full`). Trakt asks apps to cache its
  images on their server: they go through the image proxy, which does.
* TMDB: an API Read Access Token or v3 API key (its sign-up form asks for more personal details). Adds rows per
  streaming service in India. Film pages use this key too.

Keys entered on the page are kept in data\\web\\trakt.json and data\\web\\tmdb.json (local data, never in the
repository) and reach the viewer's other devices with the history sync (watchtracker.catalog_keys). config\\metadata.toml / WATCHTRACKER_TMDB_* still work for TMDB and win. Lists are cached for
6 h in the metadata cache, so a page view usually costs the catalog nothing.

A title found here is played by searching the viewer's sources for it (FindPage): the catalog only says what
exists and how it is rated.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, timedelta
from pathlib import Path

from watchtracker import catalog_keys
from watchtracker.catalog_keys import TMDB_KEY_RE, TMDB_TOKEN_RE, TRAKT_ID_RE

from .metadata import MetadataError, MetadataService, Stale

log = logging.getLogger(__name__)

LIST_TTL_S = 6 * 3600
TITLE_TTL_S = 24 * 3600       # one title's seasons and texts
LOOK_TTL_S = 7 * 24 * 3600     # one title's artwork and trailers
REGION = "IN"
IMG = "https://image.tmdb.org/t/p/"
# Trailers and title art are asked for in these languages (TMDB gives only English ones otherwise).
LOOK_LANGS = "en,hi,null,ta,te,ml,kn,pa,bn,mr,ja,ko"
LANGUAGES = (("hi", "Hindi"), ("en", "English"), ("ta", "Tamil"), ("te", "Telugu"), ("ml", "Malayalam"), ("kn", "Kannada"),
             ("pa", "Punjabi"), ("bn", "Bengali"), ("mr", "Marathi"), ("ja", "Japanese"), ("ko", "Korean"), ("es", "Spanish"), ("fr", "French"))
SORTS = {"popular": "popularity.desc", "rating": "vote_average.desc", "new": "date"}
# TMDB streaming-service rows, by TMDB's provider name in India (ids are looked up, they change).
SERVICES = (("Netflix", ("netflix",)), ("Prime Video", ("amazon prime video",)),
            ("JioHotstar", ("jiohotstar", "hotstar", "disney plus hotstar")))
TRAKT = "https://api.trakt.tv"


class CatalogError(Exception):
    def __init__(self, message: str, status: int = 409, code: str = "catalog"):
        super().__init__(message)
        self.status, self.code = status, code


class Catalog:
    def __init__(self, meta: MetadataService, data_dir: Path):
        self.meta = meta
        self.dir = data_dir
        self._stamp: tuple | None = None
        self._asked: set[str] = set()       # shows looked up in the background in this run
        self._pool = ThreadPoolExecutor(8, thread_name_prefix="catalog")
        self._looking: dict[str, object] = {}        # artwork being fetched, by what was asked
        self.trakt_id: str | None = None
        self._tmdb_saved = False            # the TMDB key came from the page (so the page may remove it)
        self.refresh()

    # ------------------------------------------------------------ keys
    def refresh(self) -> None:
        """Takes over keys that changed on disk: the history sync brings what another device connected or removed."""
        stamp = catalog_keys.stamp(self.dir)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        self.trakt_id = catalog_keys.read(self.dir, "trakt").get("client_id")
        keys = self.meta.keys
        if keys.tmdb and not self._tmdb_saved:
            return                                              # config\metadata.toml wins
        saved = catalog_keys.read(self.dir, "tmdb")
        keys.tmdb_token, keys.tmdb_key = saved.get("read_token"), saved.get("api_key")
        self._tmdb_saved = bool(keys.tmdb)

    @property
    def source(self) -> str | None:
        """The catalog Discover uses: Trakt when it has a key, else TMDB, else none (MovieBox's front page)."""
        self.refresh()
        return "trakt" if self.trakt_id else "tmdb" if self.meta.keys.tmdb else None

    def sources(self) -> list[str]:
        """Catalogs with a key, preferred first."""
        self.refresh()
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
        """A Trakt Client ID or a TMDB token / key: checked against the service, then kept."""
        value = (value or "").strip()
        if TRAKT_ID_RE.match(value):
            old, self.trakt_id = self.trakt_id, value
            try:
                self._trakt("/movies/trending", limit=1)
            except MetadataError as e:
                self.trakt_id = old
                raise CatalogError(f"Trakt did not accept that Client ID ({e})", 400, "bad_key") from None
            catalog_keys.save(self.dir, "trakt", "client_id", value)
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
        catalog_keys.save(self.dir, "tmdb", field, value)
        self._tmdb_saved = True
        log.info("catalog: TMDB key saved")
        return self.status()

    def remove(self, which: str) -> dict:
        if which == "trakt":
            self.trakt_id = None
            catalog_keys.save(self.dir, "trakt")
        elif which == "tmdb" and self._tmdb_saved:
            self.meta.keys.tmdb_token = self.meta.keys.tmdb_key = None
            self._tmdb_saved = False
            catalog_keys.save(self.dir, "tmdb")
        else:
            raise CatalogError("that key was not added on this page (config\\metadata.toml)", 409, "not_removable")
        log.info("catalog: %s key removed", which)
        return self.status()

    # ------------------------------------------------------------ fetching
    def _patient(self, ask):
        """One request, asked again when the connection is dropped: some Indian ISPs reset about every second one to
        TMDB. Per request, so that a title's later request does not throw away its earlier ones."""
        until = time.monotonic() + 15
        for wait in (0.2, 0.4, 0.8, 1.5, None):
            try:
                return ask()
            except MetadataError as e:
                if wait is None or time.monotonic() > until or not str(e).startswith("network"):
                    raise
                time.sleep(wait)

    def _cached(self, kind: str, key: str, fetch, ttl: float = LIST_TTL_S):
        try:
            return self.meta.cached(kind, f"cat:{key}", fetch, ttl=ttl, fail_ttl=10)      # "Try again" must try again
        except Stale as s:
            if s.value is not None:
                return s.value
            raise CatalogError(f"{'Trakt' if kind == 'trakt' else 'TMDB'}: {s.error}", 502, "catalog_failed") from None

    def _trakt(self, path: str, **params):
        headers = {"trakt-api-version": "2", "trakt-api-key": self.trakt_id or "", "Content-Type": "application/json"}
        return self._patient(lambda: self.meta._json(f"{TRAKT}{path}?" + urllib.parse.urlencode(params), headers))

    def _tmdb(self, path: str, **params):
        return self._patient(lambda: self.meta._tmdb(path, **params))

    def _trakt_list(self, key: str, path: str, **params) -> list:
        return self._cached("trakt", key, lambda: self._trakt(path, extended="full", limit=20, **params)) or []

    def _tmdb_get(self, key: str, path: str, **params) -> dict:
        return self._cached("tmdb", key, lambda: self._tmdb(path, **params)) or {}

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
                "poster": self._poster(f"{IMG}w342{poster}") if poster else None,
                "backdrop": self._poster(f"{IMG}w780{r['backdrop_path']}") if r.get("backdrop_path") else None,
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
        for label, pid in self._services():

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

    def _services(self) -> list[tuple[str, int]]:
        """The streaming services there are in this country, with TMDB's number for each."""
        try:
            data = self._tmdb_get("providers-in", "/watch/providers/movie", watch_region=REGION)
        except CatalogError:
            return []
        names = {(p.get("provider_name") or "").lower(): p.get("provider_id") for p in data.get("results") or []}
        return [(label, pid) for label, wanted in SERVICES if (pid := next((names[n] for n in wanted if names.get(n)), None))]

    def _genres(self, kind: str) -> list[dict]:
        tv = "tv" if kind == "series" else "movie"
        data = self._cached("tmdb", f"genres:{tv}", lambda: self._tmdb(f"/genre/{tv}/list"), ttl=LOOK_TTL_S) or {}
        return [{"id": x["id"], "name": x["name"]} for x in data.get("genres") or [] if x.get("id") and x.get("name")]

    def _need_tmdb(self) -> None:
        self.refresh()
        if "tmdb" not in self.sources():
            raise CatalogError("This needs a TMDB connection", 409, "no_catalog")

    def filters(self, kind: str) -> dict:
        """What Movies / Series can be narrowed by."""
        self._need_tmdb()
        return {"genres": self._genres(kind), "services": [{"id": pid, "name": label} for label, pid in self._services()],
                "languages": [{"id": c, "name": n} for c, n in LANGUAGES]}

    def browse(self, kind: str, *, genre: int | None = None, year: str | None = None, rating: int | None = None,
               language: str | None = None, service: int | None = None, sort: str = "popular", page: int = 1) -> dict:
        """One page of titles that fit the filters. `year` is "2024" or a decade, "1990s"."""
        self._need_tmdb()
        tv = kind == "series"
        day = "first_air_date" if tv else "primary_release_date"
        today = date.today().isoformat()
        by = SORTS.get(sort, SORTS["popular"])
        p: dict = {"include_adult": "false", "page": page, "sort_by": f"{day}.desc" if by == "date" else by, f"{day}.lte": today}
        if genre:
            p["with_genres"] = genre
        if year and (m := re.fullmatch(r"(\d{4})(s?)", year)):
            first = int(m[1])
            p[f"{day}.gte"] = f"{first}-01-01"
            p[f"{day}.lte"] = min(today, f"{first + 9 if m[2] else first}-12-31")
        if rating:
            p["vote_average.gte"] = rating
        # A perfect score from three people, or something nobody has heard of, is not what was asked for.
        p["vote_count.gte"] = 200 if sort == "rating" or rating else 10 if sort == "new" else 3
        if language:
            p["with_original_language"] = language
        if service:
            p.update(with_watch_providers=service, watch_region=REGION)
        key = "browse:" + urllib.parse.urlencode(sorted({**p, "tv": tv}.items()))
        data = self._tmdb_get(key, f"/discover/{'tv' if tv else 'movie'}", **p)
        return {"items": self._tmdb_items(data, kind), "page": page, "pages": min(int(data.get("total_pages") or 1), 500),
                "total": data.get("total_results") or 0}

    def kind_rows(self, kind: str) -> dict:
        """The Movies or Series page: what is popular now, then genre by genre."""
        self._need_tmdb()
        tv, g = ("tv" if kind == "series" else "movie"), self._tmdb_get
        many = "series" if tv == "tv" else "movies"
        genres = {x["name"]: x["id"] for x in self._genres(kind)}
        wanted = ("Drama", "Crime", "Comedy", "Sci-Fi & Fantasy", "Action & Adventure", "Mystery", "Animation", "Documentary") if tv == "tv" \
            else ("Action", "Thriller", "Comedy", "Science Fiction", "Drama", "Horror", "Romance", "Animation", "Crime", "Documentary")

        def some(**kw):
            return lambda: self.browse(kind, **kw)["items"]
        rows = [("trending", f"Trending {many}", lambda: self._tmdb_items(g(f"{tv}-trend", f"/trending/{tv}/week"), kind), {}),
                ("hi", f"Popular Hindi {many}", some(language="hi"), {"lang": "hi"})]
        rows += [(f"svc-{pid}", f"On {label}", some(service=pid), {"service": pid}) for label, pid in self._services()]
        rows += [(f"g-{genres[n]}", n, some(genre=genres[n]), {"genre": genres[n]}) for n in wanted if n in genres]
        rows.append(("top", "Highest rated", some(sort="rating"), {"sort": "rating"}))

        def one(row):
            try:
                return {"id": row[0], "title": row[1], "items": row[2](), "filter": row[3]}
            except CatalogError as e:
                log.info("catalog row %s: %s", row[0], e)
                return None
        out = [r for r in self._pool.map(one, rows) if r and r["items"]]
        if not out:
            raise CatalogError("The catalog did not answer; try again in a minute", 502, "catalog_failed")
        return {"rows": out}

    # ------------------------------------------------------------ how a title looks: logo, artwork, trailers
    def _look(self, tv: str, tid: int) -> dict | None:
        """The title's own logo, wide pictures with and without its name, and its trailers (raw addresses)."""
        return self._cached("tmdb", f"look2:{tv}:{tid}", lambda: look_of(self._tmdb(
            f"/{tv}/{tid}", append_to_response="images,videos," + ("content_ratings" if tv == "tv" else "release_dates"),
            include_image_language=LOOK_LANGS, include_video_language=LOOK_LANGS), tv == "tv"), ttl=LOOK_TTL_S)

    def _find_id(self, title: str, year: int | None, series: bool) -> int | None:
        """TMDB's number for a title a source lists, when there is no doubt."""
        kind, name, orig, first = ("tv", "name", "original_name", "first_air_date") if series else \
            ("movie", "title", "original_title", "release_date")

        def fetch():
            for extra in ({}, {"first_air_date_year" if series else "year": year} if year else None):
                if extra is None:
                    break
                found = [{"id": r["id"], "names": [r.get(name), r.get(orig)], "year": _year(r.get(first)), "weight": r.get("vote_count") or 0}
                         for r in self._tmdb(f"/search/{kind}", query=title, include_adult="false", **extra).get("results") or [] if r.get("id")]
                if hit := pick_title(found, title, year, series):
                    return hit["id"]
            return None
        return self._cached("tmdb", f"id:{kind}:{_norm(title)}:{year or ''}", fetch, ttl=LOOK_TTL_S)

    def dress(self, look: dict | None) -> dict | None:
        """A look with its pictures at this server's own addresses."""
        if not look:
            return None
        out = dict(look)
        for k in ("logo", "card", "backdrop", "backdrop_full"):
            out[k] = self._poster(look.get(k))
        out["trailers"] = [{**t, "thumb": self._poster(f"https://i.ytimg.com/vi/{t['key']}/mqdefault.jpg")} for t in look.get("trailers") or []]
        return out

    def _ask_look(self, ask: dict) -> dict | None:
        m = re.fullmatch(r"tmdb:(movie|series):(\d+)", ask.get("id") or "")
        if m:
            return self._look("tv" if m[1] == "series" else "movie", int(m[2]))
        series = ask.get("k") == "series"
        tid = self._find_id(plain_title(ask["t"]), ask.get("y"), series)
        return self._look("tv" if series else "movie", tid) if tid else None

    def looks(self, asks: list[dict], wait_s: float = 4.0) -> dict:
        """Many titles at once, in the order asked: each is a look, None (nothing is known) or "pending". The network to
        TMDB may be slow: what is there is returned in time, the rest is ready when asked again."""
        self.refresh()
        if "tmdb" not in self.sources():
            return {"items": [None] * len(asks)}
        keys = [repr(sorted(a.items())) for a in asks]
        jobs = {}
        for k, a in zip(keys, asks):
            job = self._looking.get(k)
            if job is None:
                job = self._looking[k] = self._pool.submit(self._ask_look, a)
            jobs[k] = job
        wait(jobs.values(), timeout=wait_s)
        out = []
        for k in keys:
            job = jobs[k]
            if not job.done():
                out.append("pending")
                continue
            self._looking.pop(k, None)
            try:
                out.append(self.dress(job.result()))
            except (CatalogError, MetadataError) as e:
                log.info("look: %s", e)
                out.append(None)
        return {"items": out}

    def spotlight(self, kind: str | None = None, n: int = 6) -> dict:
        """The few titles a page opens with: trending ones that have a picture, each with its look."""
        self._need_tmdb()
        g = self._tmdb_get
        if kind:
            tv = "tv" if kind == "series" else "movie"
            data = g(f"{tv}-trend", f"/trending/{tv}/week")
        else:
            data = g("trending", "/trending/all/week")
        raw = [r for r in data.get("results") or [] if r.get("backdrop_path") and r.get("overview")][:n + 4]
        items = [x for x in (self._tmdb_item(r, kind) for r in raw) if x and x["title"]]
        looks = self.looks([{"id": x["id"]} for x in items], 6.0)["items"]
        out = [{**x, "rank": i + 1, "look": lk} for i, (x, lk) in enumerate(zip(items, looks)) if isinstance(lk, dict)]
        return {"items": out[:n]}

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

    # ------------------------------------------------------------ one title: what it really consists of
    def title_info(self, title: str, year: int | None, series: bool) -> dict:
        """The official record of a title a source lists: its seasons with every episode (name, air date, synopsis),
        overview, genres, running time, poster. The streaming sources are uploads: they miss seasons, count wrong
        and often have no text at all. {"matched": False} when no record is clearly this title: nothing is better
        than another show's episodes."""
        self.refresh()
        none = {"matched": False}
        title = plain_title(title)
        if not title or not self.sources():
            return none
        key = f"{'tv' if series else 'film'}:{_norm(title)}:{year or ''}"
        for source in ("tmdb", "trakt"):                       # TMDB has names, pictures and dates in one answer
            if source not in self.sources():
                continue
            fetch = self._tmdb_title if source == "tmdb" else self._trakt_title
            try:
                found = self._cached(source, f"title5:{key}", lambda: fetch(title, year, series), ttl=TITLE_TTL_S)
            except CatalogError as e:
                log.info("title info: %s", e)
                continue
            if found:
                out = {"matched": True, "source": source, **found}
                out["poster"] = self._poster(out.pop("poster_url", None))
                out["backdrop"] = self._poster(out.pop("backdrop_url", None))
                out["look"] = self.dress(out.get("look"))
                out["people"] = [{**p, "photo": self._poster(p["photo"])} for p in out.get("people") or []]
                out["similar"] = self._tmdb_items({"results": out.get("similar") or []}, "series" if series else "movie", 18)
                out["seasons"] = [{**s, "episodes": [{**e, "still": self._poster(e.get("still"))} for e in s["episodes"]]}
                                  for s in out["seasons"]] if out.get("seasons") else out.get("seasons")
                if out["seasons"] is None:
                    del out["seasons"]
                if out.get("imdb_id"):
                    rated = self.meta.imdb_rating(out["imdb_id"], [])
                    if rated and rated.get("votes", 0) >= 50:
                        out["imdb_rating"] = f"{rated['value']:.1f}"
                return out
        return none

    def episodes_aired(self, title: str, year: int | None) -> dict[int, int] | None:
        """{season: episodes that are out}, from what is already known (never waits for the network); None when not
        known yet, in which case it is looked up in the background for the next time."""
        title = plain_title(title)
        key = f"tv:{_norm(title)}:{year or ''}"
        for source in self.sources():
            hit = self.meta.cache.get(f"{source}:cat:title5:{key}")
            if hit and hit[2] and hit[0]:
                return {s["number"]: sum(1 for e in s["episodes"] if _aired(e.get("air_date"))) for s in hit[0]["seasons"]}
            if hit and time.time() - hit[1] < TITLE_TTL_S:
                return None
        if self.sources() and key not in self._asked:
            self._asked.add(key)
            threading.Thread(target=self.title_info, args=(title, year, True), name="title-info", daemon=True).start()
        return None

    def _tmdb_title(self, title: str, year: int | None, series: bool) -> dict | None:
        get = self._tmdb
        kind, name, orig, first = ("tv", "name", "original_name", "first_air_date") if series else \
            ("movie", "title", "original_title", "release_date")
        found = [{"id": r["id"], "names": [r.get(name), r.get(orig)], "year": _year(r.get(first)),
                  "weight": r.get("vote_count") or 0}
                 for r in get(f"/search/{kind}", query=title, include_adult="false").get("results") or [] if r.get("id")]
        hit = pick_title(found, title, year, series)
        if hit is None and year:                               # a common name: the year narrows the search itself
            more = get(f"/search/{kind}", query=title, include_adult="false",
                       **{"first_air_date_year" if series else "year": year}).get("results") or []
            hit = pick_title([{"id": r["id"], "names": [r.get(name), r.get(orig)], "year": _year(r.get(first)),
                               "weight": r.get("vote_count") or 0} for r in more if r.get("id")], title, year, series)
        if hit is None:
            return None
        base = f"/{kind}/{hit['id']}"
        d = get(base, append_to_response="external_ids,credits,recommendations,images,videos," + ("content_ratings" if series else "release_dates"),
                include_image_language=LOOK_LANGS, include_video_language=LOOK_LANGS)
        out = {"id": f"tmdb:{'series' if series else 'movie'}:{hit['id']}", "title": d.get(name), "year": _year(d.get(first)), "overview": d.get("overview") or None,
               "genres": [g["name"] for g in d.get("genres") or [] if g.get("name")],
               "imdb_id": (d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id"),
               "poster_url": f"https://image.tmdb.org/t/p/w500{d['poster_path']}" if d.get("poster_path") else None,
               "backdrop_url": f"https://image.tmdb.org/t/p/w1280{d['backdrop_path']}" if d.get("backdrop_path") else None,
               "cast": [c["name"] for c in ((d.get("credits") or {}).get("cast") or [])[:5] if c.get("name")],
               "look": look_of(d, series),
               "people": [{"name": c["name"], "character": c.get("character") or None,
                           "photo": f"{IMG}w185{c['profile_path']}" if c.get("profile_path") else None}
                          for c in ((d.get("credits") or {}).get("cast") or [])[:20] if c.get("name")],
               "similar": [{k: r.get(k) for k in ("id", "title", "name", "original_title", "original_name", "release_date", "first_air_date",
                                                  "poster_path", "backdrop_path", "vote_average", "vote_count", "overview")}
                           for r in ((d.get("recommendations") or {}).get("results") or [])[:18]]}
        if not series:
            out["runtime_min"] = d.get("runtime") or None
            out["director"] = ", ".join(c["name"] for c in ((d.get("credits") or {}).get("crew") or [])
                                        if c.get("job") == "Director")[:120] or None
            return out
        numbers = [x["season_number"] for x in d.get("seasons") or [] if (x.get("season_number") or 0) > 0]
        seasons = []
        for i in range(0, len(numbers), 20):                   # TMDB appends at most 20 to one answer
            part = numbers[i:i + 20]
            r = get(base, append_to_response=",".join(f"season/{n}" for n in part))
            for n in part:
                sd = r.get(f"season/{n}") or {}
                eps = [{"number": e["episode_number"], "title": e.get("name") or None, "overview": e.get("overview") or None,
                        "air_date": e.get("air_date") or None, "runtime_min": e.get("runtime") or None,
                        "still": f"{IMG}w300{e['still_path']}" if e.get("still_path") else None}
                       for e in sd.get("episodes") or [] if e.get("episode_number")]
                if eps:
                    seasons.append({"number": n, "episodes": eps})
        out["seasons"], out["status"] = seasons, d.get("status")
        return out

    def _trakt_title(self, title: str, year: int | None, series: bool) -> dict | None:
        kind = "show" if series else "movie"
        found = []
        for r in self._trakt(f"/search/{kind}", query=title, extended="full", limit=20) or []:
            o = r.get(kind) if isinstance(r, dict) else None
            if isinstance(o, dict) and (o.get("ids") or {}).get("trakt"):
                found.append({"id": o["ids"]["trakt"], "names": [o.get("title"), o.get("original_title")],
                              "year": o.get("year"), "weight": o.get("votes") or 0, "raw": o})
        hit = pick_title(found, title, year, series)
        if hit is None:
            return None
        o = hit["raw"]
        posters = ((o.get("images") or {}).get("poster")) or []
        out = {"title": o.get("title"), "year": o.get("year"), "overview": o.get("overview") or None,
               "genres": [g.replace("-", " ").title() for g in o.get("genres") or []], "imdb_id": o["ids"].get("imdb"),
               "poster_url": posters[0] if posters else None, "cast": [],
               "runtime_min": None if series else o.get("runtime") or None, "status": o.get("status")}
        if series:
            out["seasons"] = [
                {"number": x["number"], "episodes": [
                    {"number": e["number"], "title": e.get("title"), "overview": e.get("overview"),
                     "air_date": (e.get("first_aired") or "")[:10] or None, "runtime_min": e.get("runtime") or None}
                    for e in x.get("episodes") or [] if e.get("number")]}
                for x in self._trakt(f"/shows/{hit['id']}/seasons", extended="full,episodes") or [] if x.get("number")]
        return out


def look_of(d: dict, series: bool) -> dict:
    """Logo, pictures, trailers and age rating out of one TMDB title record (with images and videos appended)."""
    images, native = d.get("images") or {}, d.get("original_language")

    def best(kind: str, *langs) -> str | None:
        for lang in langs:
            found = [x for x in images.get(kind) or [] if x.get("iso_639_1") == lang and x.get("file_path")]
            if found:
                return max(found, key=lambda x: (x.get("vote_average") or 0, x.get("vote_count") or 0))["file_path"]
        return None
    logo, titled = best("logos", "en", native, "hi", None), best("backdrops", "en", native, "hi")
    plain = best("backdrops", None) or d.get("backdrop_path")
    rank = {"Trailer": 0, "Teaser": 1, "Clip": 2}
    videos = [v for v in (d.get("videos") or {}).get("results") or []
              if v.get("site") == "YouTube" and v.get("type") in rank and re.fullmatch(r"[\w-]{6,20}", v.get("key") or "")]
    videos.sort(key=lambda v: (rank[v["type"]], not v.get("official"), v.get("iso_639_1") not in ("en", native)))
    if series:
        rated = {r.get("iso_3166_1"): r.get("rating") for r in (d.get("content_ratings") or {}).get("results") or []}
    else:
        rated = {r.get("iso_3166_1"): next((x["certification"] for x in r.get("release_dates") or [] if x.get("certification")), None)
                 for r in (d.get("release_dates") or {}).get("results") or []}
    return {"logo": f"{IMG}w500{re.sub(r'[.]svg$', '.png', logo)}" if logo else None,
            "card": f"{IMG}w780{titled}" if titled else None,
            "backdrop": f"{IMG}w1280{plain}" if plain else None,
            "backdrop_full": f"{IMG}original{plain}" if plain else None,
            "trailers": [{"key": v["key"], "name": v.get("name") or v["type"], "type": v["type"]} for v in videos[:8]],
            "certificate": rated.get(REGION) or rated.get("US") or None,
            "runtime_min": d.get("runtime") or None, "seasons": d.get("number_of_seasons") or None,
            "genres": [g["name"] for g in d.get("genres") or [] if g.get("name")][:3]}


def plain_title(title: str | None) -> str:
    """A source's title without what it adds: "Farzi [Hindi]", "Mirzapur (Season 2)", "Panchayat S1-S5"."""
    t = re.sub(r"\s*[\[(][^\])]*[\])]\s*$", "", title or "").strip()
    t = re.sub(r"\s*[-:]?\s+(?:seasons?\s*\d+|s\d{1,2})(?:\s*(?:-|to)\s*s?\d{1,2})?\s*$", "", t, flags=re.I).strip()
    return t or (title or "").strip()


def next_out(aired: dict[int, int] | None, season: int | None, episode: int) -> tuple[int | None, int] | None:
    """Where a show really goes on: the episode itself, the next season's first, or None when nothing more is out.
    `aired` as Catalog.episodes_aired gives it; what it does not know stays as it is."""
    n = season or 1
    if not aired or n not in aired or max(aired) < n or episode <= aired[n]:
        return season, episode
    return (n + 1, 1) if aired.get(n + 1) else None


def _norm(s: str | None) -> str:
    s = unicodedata.normalize("NFKD", (s or "").casefold().replace("&", " and "))
    return " ".join("".join(c if c.isalnum() else " " for c in s if not unicodedata.combining(c) or not c.isascii()).split())


def _year(when) -> int | None:
    return int(when[:4]) if isinstance(when, str) and when[:4].isdigit() else None


def _aired(day: str | None) -> bool:
    return bool(day) and day <= date.today().isoformat()


def pick_title(found: list[dict], title: str, year: int | None, series: bool) -> dict | None:
    """The one record that is this title: the same name, and the year when the source gives one. A source's year for
    a series may be that of any season, so it only has to be no earlier than the show. Several left: the one everybody
    means, when it is far better known than the next."""
    want = _norm(title)
    same = [f for f in found if want and want in {_norm(n) for n in f["names"]}]
    if not same and year and want:                             # "Scam 1992" is "Scam 1992: The Harshad Mehta Story"
        same = [f for f in found if f["year"] == year and
                any(_norm((n or "").split(":")[0]) == want for n in f["names"] if ":" in (n or ""))]
        return same[0] if len(same) == 1 else None
    if year:
        near = [f for f in same if f["year"] and abs(f["year"] - year) <= 1]
        if len(near) == 1:
            return near[0]
        if near:
            same = near
        elif series:
            same = [f for f in same if f["year"] and f["year"] <= year]
        else:
            return None
    if len(same) < 2:
        return same[0] if same else None
    same.sort(key=lambda f: -f["weight"])
    return same[0] if same[0]["weight"] >= 20 and same[0]["weight"] >= 5 * max(1, same[1]["weight"]) else None
