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
from datetime import date, timedelta
from pathlib import Path

from watchtracker import catalog_keys
from watchtracker.catalog_keys import TMDB_KEY_RE, TMDB_TOKEN_RE, TRAKT_ID_RE

from .metadata import MetadataError, MetadataService, Stale

log = logging.getLogger(__name__)

LIST_TTL_S = 6 * 3600
TITLE_TTL_S = 24 * 3600       # one title's seasons and texts
REGION = "IN"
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
                found = self._cached(source, f"title3:{key}", lambda: fetch(title, year, series), ttl=TITLE_TTL_S)
            except CatalogError as e:
                log.info("title info: %s", e)
                continue
            if found:
                out = {"matched": True, "source": source, **found}
                out["poster"] = self._poster(out.pop("poster_url", None))
                out["backdrop"] = self._poster(out.pop("backdrop_url", None))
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
            hit = self.meta.cache.get(f"{source}:cat:title3:{key}")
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
        d = get(base, append_to_response="external_ids,credits")
        out = {"title": d.get(name), "year": _year(d.get(first)), "overview": d.get("overview") or None,
               "genres": [g["name"] for g in d.get("genres") or [] if g.get("name")],
               "imdb_id": (d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id"),
               "poster_url": f"https://image.tmdb.org/t/p/w500{d['poster_path']}" if d.get("poster_path") else None,
               "backdrop_url": f"https://image.tmdb.org/t/p/w1280{d['backdrop_path']}" if d.get("backdrop_path") else None,
               "cast": [c["name"] for c in ((d.get("credits") or {}).get("cast") or [])[:5] if c.get("name")]}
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
                        "air_date": e.get("air_date") or None, "runtime_min": e.get("runtime") or None}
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
