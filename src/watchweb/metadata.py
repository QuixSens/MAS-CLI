"""Film metadata and ratings for the film page, from documented, permitted sources only.

Sources and what each one is used for (see docs\\WEB.md, "Film pages"):

  Wikidata (no key, CC0)        identity: IMDb / TMDb / Letterboxd / Rotten Tomatoes ids; director, cast,
                                genres, countries, languages, companies, release date, runtime, franchise,
                                other films by the director; dated review scores people recorded there
                                (Rotten Tomatoes Tomatometer and audience score, IMDb), shown with their date
  Wikipedia (no key, CC BY-SA)  synopsis (the article's lead) and the article's poster image
  Wikimedia Commons             cast photos (freely licensed files only)
  IMDb non-commercial datasets  the current IMDb rating and vote count (title.ratings.tsv.gz, refreshed daily
  (no key, personal use)        by IMDb; downloaded at most every two days into cache\\web\\imdb)
  TMDb (optional key)           overview, posters, backdrops, cast with characters and photos, directing
                                credits, the director's other films, trailers, reviews, recommendations,
                                collections, TMDB's own user score
  OMDb (optional key)           current Tomatometer and IMDb rating
  Letterboxd ratings embed      the documented iframe (letterboxd.com/about/embed-our-ratings) with the film's
                                ratings chart and weighted average; built from the TMDB / IMDb id here, loaded
                                by the viewer's browser, never fetched or read by this server

Letterboxd's API is private (approved partners only) and neither Letterboxd nor
Rotten Tomatoes allows scraping, so neither is scraped. Rotten Tomatoes scores
come only from OMDb (current) or values recorded on Wikidata (shown with their
date, marked "dated" when older than a year); otherwise the page says they are
unavailable and links to the film on their site.

Nothing is guessed: identification needs the title AND the year (or, without a
year, the runtime) to agree, and two candidates that both fit mean "ambiguous",
not a pick. Every provider result is cached in cache\\web\\metadata.db with its
own lifetime; a failing provider keeps serving what it said last (marked
stale) and never blocks the page or playback. The transport is a plain sync
callable(url, headers) -> (status, headers, body), run in a thread; tests pass
a fake.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from watchtracker.works import work_title

from . import ratings as ratings_mod

log = logging.getLogger("watchweb.metadata")

TIMEOUT_S = 15
MAX_BODY = 64 * 1024 * 1024
UA = "WatchTrackerLocal/1.0 (personal, non-commercial film tracker running on one PC)"

DAY = 86400
TTL = {"wd-entity": 30 * DAY, "wd-search": 7 * DAY, "wd-cand": 7 * DAY, "wd-labels": 60 * DAY, "wd-image": 60 * DAY,
       "wd-related": 14 * DAY, "wiki": 30 * DAY, "wiki-thumb": 30 * DAY, "imdb": 2 * DAY, "tmdb": 7 * DAY,
       "tmdb-search": 7 * DAY, "omdb": 3 * DAY, "kitsu": 3 * DAY, "mal": DAY}
FAIL_TTL_S = 15 * 60                 # a failed request is not repeated for this long
TMDB_HOSTS = ("api.tmdb.org", "api.themoviedb.org")      # both TMDb's own; Indian networks cut off the second far more often
IMDB_REFRESH_S = 2 * DAY
IMDB_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"

LETTERBOXD_EMBED = "https://embed.letterboxd.com/{ref}/embed-histogram/?theme={theme}"
RECORDED_FRESH_DAYS = 365            # a score recorded on Wikidata longer ago than this (or undated) is "dated"

FILM_CLASSES = ("Q11424", "Q24869", "Q202866", "Q506240", "Q20650540", "Q226730", "Q93204")  # film, feature, animated, TV film, anime film, silent, short
RUNTIME_SLACK_S = 600


class MetadataError(Exception):
    pass


# ---------------------------------------------------------------------------
# configuration: optional keys in config\metadata.toml (or environment variables)

@dataclass
class Keys:
    tmdb_token: str | None = None        # TMDb v4 "API Read Access Token"
    tmdb_key: str | None = None          # or a TMDb v3 API key
    omdb_key: str | None = None
    mal_client_id: str | None = None     # MyAnimeList API v2 Client ID (anime pages)
    contact: str | None = None           # added to the User-Agent (Wikimedia asks for a way to reach you)

    @classmethod
    def load(cls, path: Path | None) -> "Keys":
        data = {}
        if path is not None:
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            except (OSError, tomllib.TOMLDecodeError) as e:
                log.warning("ignoring %s: %s", path, e)
        tm, om, mal = data.get("tmdb") or {}, data.get("omdb") or {}, data.get("mal") or {}

        def pick(env, value):
            v = os.environ.get(env) or value
            return v.strip() if isinstance(v, str) and v.strip() else None
        return cls(pick("WATCHTRACKER_TMDB_TOKEN", tm.get("read_token")), pick("WATCHTRACKER_TMDB_KEY", tm.get("api_key")),
                   pick("WATCHTRACKER_OMDB_KEY", om.get("api_key")), pick("WATCHTRACKER_MAL_CLIENT_ID", mal.get("client_id")),
                   pick("WATCHTRACKER_METADATA_CONTACT", data.get("contact")))

    @property
    def tmdb(self) -> bool:
        return bool(self.tmdb_token or self.tmdb_key)


def urllib_transport(url: str, headers: dict) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            body = r.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise MetadataError("response too large")
            return r.status, {k.lower(): v for k, v in r.headers.items()}, body
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, b""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise MetadataError(f"network: {getattr(e, 'reason', e)}") from None


# ---------------------------------------------------------------------------
# cache

class Cache:
    """key -> JSON value with the time it was fetched; failures are entries too (ok=0)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._c = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10)
        self._c.execute("PRAGMA journal_mode=WAL")
        self._c.execute("CREATE TABLE IF NOT EXISTS entry (key TEXT PRIMARY KEY, value TEXT, fetched_at INTEGER NOT NULL,"
                        " ok INTEGER NOT NULL)")
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[object, float, bool] | None:
        with self._lock:
            row = self._c.execute("SELECT value, fetched_at, ok FROM entry WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        return (json.loads(row[0]) if row[0] is not None else None), row[1] / 1000, bool(row[2])

    def put(self, key: str, value, ok: bool = True):
        with self._lock:
            if ok:
                self._c.execute("INSERT OR REPLACE INTO entry(key, value, fetched_at, ok) VALUES (?,?,?,1)",
                                (key, json.dumps(value, separators=(",", ":")), int(time.time() * 1000)))
            else:   # keep the last good value, note the failure time
                self._c.execute("INSERT INTO entry(key, value, fetched_at, ok) VALUES (?, NULL, ?, 0)"
                                " ON CONFLICT(key) DO UPDATE SET ok=0, fetched_at=excluded.fetched_at"
                                " WHERE entry.ok = 0", (key, int(time.time() * 1000)))

    def close(self):
        with self._lock:
            self._c.close()


class Stale(Exception):
    """A refresh failed; `value` is the last good answer (possibly None)."""

    def __init__(self, value, error):
        super().__init__(str(error))
        self.value, self.error = value, error


# ---------------------------------------------------------------------------
# helpers

def _year_of(s) -> int | None:
    m = re.match(r"[+-]?(\d{4})", str(s or ""))
    return int(m.group(1)) if m else None


def commons_thumb(filename: str | None, width: int = 250) -> str | None:
    """A Wikimedia Commons file's thumbnail URL (computed: the image proxy does not follow redirects). Commons
    renders only its standard widths (120, 250, 330, 500, ...); others answer 400."""
    if not filename:
        return None
    name = filename.replace(" ", "_")
    if not re.search(r"\.(jpe?g|png|webp)$", name, re.I):
        return None
    h = hashlib.md5(name.encode("utf-8")).hexdigest()
    q = urllib.parse.quote(name)
    return f"https://upload.wikimedia.org/wikipedia/commons/thumb/{h[0]}/{h[:2]}/{q}/{width}px-{q}"


def _plain_url(url: str) -> str:
    """The file URL without the tracking query the API appends (?utm_source=...): one URL per file, so the
    image cache and Wikimedia's own cache both see the same address."""
    return re.sub(r"\?utm_[^#]*$", "", url)


def parse_score(text: str) -> tuple[float, float] | None:
    """'93%' -> (93, 100); '8.2/10' -> (8.2, 10); '3.9/5' -> (3.9, 5)."""
    t = (text or "").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", t)
    if m:
        return float(m.group(1)), 100.0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", t)
    if m and float(m.group(2)) > 0:
        return float(m.group(1)), float(m.group(2))
    return None


def letterboxd_embed(tmdb_id=None, imdb_id=None, slug=None, theme: str = "dark") -> dict | None:
    """Letterboxd's documented ratings embed (letterboxd.com/about/embed-our-ratings): an iframe with the film's
    title, ratings chart and weighted average, for the film by TMDB id (preferred), IMDb id or Letterboxd slug.
    The viewer's browser loads it; this server never fetches it. None without a usable id."""
    theme = theme if theme in ("dark", "light") else "dark"
    if re.fullmatch(r"[1-9]\d{0,9}", str(tmdb_id or "")):
        ref, by = f"tmdb/{int(tmdb_id)}", "tmdb"
    elif re.fullmatch(r"tt\d{5,10}", imdb_id or ""):
        ref, by = f"imdb/{imdb_id}", "imdb"
    elif re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug or ""):
        ref, by = f"film/{slug}", "slug"
    else:
        return None
    return {"url": LETTERBOXD_EMBED.format(ref=ref, theme=theme), "by": by}


def recorded_dated(at: str | None, now: float | None = None) -> bool:
    """A value recorded on Wikidata without a date, or longer ago than RECORDED_FRESH_DAYS, may be out of date."""
    try:
        t = time.mktime(time.strptime(str(at or "")[:10], "%Y-%m-%d"))
    except ValueError:
        return True
    return ((now or time.time()) - t) / DAY > RECORDED_FRESH_DAYS


def runtime_fits(a: float | None, b: float | None) -> bool:
    return bool(a and b) and abs(a - b) <= max(RUNTIME_SLACK_S, 0.12 * max(a, b))


def _excerpt(text: str, n: int = 420) -> str:
    t = re.sub(r"\s+", " ", re.sub(r"[*_#>`]+", "", text or "")).strip()
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


# ---------------------------------------------------------------------------

class MetadataService:
    def __init__(self, cache_dir: Path, keys: Keys, images, transport=None):
        self.dir = cache_dir
        self.keys = keys
        self.images = images
        self.cache = Cache(cache_dir / "metadata.db")
        self._transport = transport or urllib_transport
        self._blocked: dict[str, float] = {}           # host -> monotonic time it may be asked again
        self._imdb_lock = threading.Lock()
        self._sem = threading.BoundedSemaphore(3)      # outgoing requests at a time (all providers)
        self._thumbs_failed = 0.0                      # monotonic time until which wiki_thumbs does not ask again

    def close(self):
        self.cache.close()

    # ------------------------------------------------------------ HTTP
    def _ua(self) -> str:
        return UA + (f"; contact: {self.keys.contact}" if self.keys.contact else "")

    def _get(self, url: str, headers: dict | None = None) -> bytes:
        host = urllib.parse.urlsplit(url).hostname or ""
        until = self._blocked.get(host)
        if until and time.monotonic() < until:
            raise MetadataError(f"{host} asked us to wait")
        h = {"User-Agent": self._ua(), "Accept": "application/json", **(headers or {})}
        with self._sem:
            status, rh, body = self._transport(url, h)
        if status == 429 or status >= 500:
            try:
                wait = float(rh.get("retry-after") or 60)
            except ValueError:
                wait = 60.0
            self._blocked[host] = time.monotonic() + min(max(wait, 10), 3600)
            raise MetadataError(f"{host} answered {status}")
        if status == 404:
            raise LookupError(url)
        if status != 200:
            raise MetadataError(f"{host} answered {status}")
        return body

    def _json(self, url: str, headers: dict | None = None):
        try:
            return json.loads(self._get(url, headers).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise MetadataError(f"bad JSON from {urllib.parse.urlsplit(url).hostname}: {e}") from None

    def cached(self, kind: str, key: str, fetch, ttl: float | None = None, fail_ttl: float = FAIL_TTL_S):
        """fetch() through the cache. Fresh -> cached; due -> refetch; failure -> Stale(last good value).
        A LookupError (404) is a definitive "nothing there" and is cached as None."""
        ck = f"{kind}:{key}"
        hit = self.cache.get(ck)
        now = time.time()
        if hit is not None:
            value, at, ok = hit
            if ok and now - at < (ttl or TTL[kind]):
                return value
            if not ok and now - at < fail_ttl:
                raise Stale(value, "the provider failed a moment ago")
        try:
            value = fetch()
        except LookupError:
            value = None
        except MetadataError as e:
            self.cache.put(ck, None, ok=False)
            raise Stale(hit[0] if hit else None, e) from None
        self.cache.put(ck, value)
        return value

    def soft(self, kind, key, fetch, problems: list, name: str, ttl=None):
        """cached(), but a failure becomes a note in `problems` and the last good value (or None)."""
        try:
            return self.cached(kind, key, fetch, ttl)
        except Stale as s:
            problems.append({"provider": name, "error": str(s.error), "stale": s.value is not None})
            return s.value

    # ------------------------------------------------------------ Wikidata
    def _wd_api(self, **params):
        return self._json("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({**params, "format": "json"}))

    def wd_search(self, title: str) -> list[str]:
        classes = "|".join(f"P31={c}" for c in FILM_CLASSES)

        def fetch():
            r = self._wd_api(action="query", list="search", srsearch=f"{title} haswbstatement:{classes}", srlimit=8,
                             srnamespace=0)
            return [h["title"] for h in r.get("query", {}).get("search", []) if re.fullmatch(r"Q\d+", h.get("title", ""))]
        return self.cached("wd-search", title.lower(), fetch) or []

    def wd_names(self, qids: list[str]) -> dict[str, list[str]]:
        """Labels and aliases (English and language-independent) of search hits: a light request."""
        if not qids:
            return {}

        def fetch():
            r = self._wd_api(action="wbgetentities", ids="|".join(qids), props="labels|aliases", languages="en|mul")
            out = {}
            for q, e in (r.get("entities") or {}).items():
                names = [v.get("value") for v in (e.get("labels") or {}).values()]
                names += [a.get("value") for al in (e.get("aliases") or {}).values() for a in al]
                out[q] = [n for n in names if n]
            return out
        return self.cached("wd-cand", ",".join(sorted(qids)), fetch) or {}

    def wd_candidates(self, title: str, qids: list[str], aliases=()) -> list[dict]:
        """Search hits whose name is this title, with the facts identification checks (from their entities;
        the SPARQL service is rate-limited by query cost, so identification does not use it)."""
        wanted = {work_title(t) for t in (title, *aliases) if t and work_title(t)}
        names = self.wd_names(qids)
        out = []
        for q in qids:
            if not wanted & {work_title(n) for n in names.get(q, [])}:
                continue
            e = self.wd_entity(q)
            if e:
                out.append({"qid": q, "label": e.get("label"), "names": names.get(q, []) + [e.get("original_title") or ""],
                            "years": e.get("years") or [], "imdb": e.get("imdb"), "tmdb": e.get("tmdb"),
                            "runtime": e.get("runtime")})
            if len(out) >= 4:
                break
        return out

    @staticmethod
    def choose(cands: list[dict], title: str, year: int | None, duration: float | None,
               aliases=()) -> tuple[dict | None, str]:
        """The one candidate that is this film, or (None, why). Title must match; then the year (any
        release year, or one year off with a fitting runtime); without a year the runtime must fit."""
        wanted = {work_title(t) for t in (title, *aliases) if t and work_title(t)}
        named = [c for c in cands if wanted & {work_title(n) for n in c["names"] + [c.get("label") or ""]}]
        if not named:
            return None, "none"
        if year:
            exact = [c for c in named if year in c["years"]]
            if not exact:
                exact = [c for c in named if any(abs(y - year) == 1 for y in c["years"])
                         and runtime_fits(c["runtime"], duration)]
        else:
            exact = [c for c in named if runtime_fits(c["runtime"], duration)]
        if len(exact) > 1 and duration:
            fitting = [c for c in exact if runtime_fits(c["runtime"], duration)]
            exact = fitting or exact
        if len(exact) == 1:
            return exact[0], "matched"
        return None, "ambiguous" if exact else "none"

    def identify(self, title: str, year: int | None, duration: float | None, aliases=()) -> dict:
        """{"status": matched|ambiguous|none|error, "imdb_id", "tmdb_id", "wikidata_id", "title", "year", "note"}"""
        problems: list = []
        try:
            q = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", title).strip()
            cands = self.wd_candidates(title, self.wd_search(q), aliases)
            best, status = self.choose(cands, title, year, duration, aliases)
        except Stale as s:
            best, status = None, "error"
            problems.append({"provider": "Wikidata", "error": str(s.error)})
        if best is None and status != "ambiguous" and self.keys.tmdb:
            try:
                best, status = self._tmdb_identify(title, year, duration)
            except Stale as s:
                problems.append({"provider": "TMDb", "error": str(s.error)})
        if best is None:
            note = {"ambiguous": "more than one film fits its title and year",
                    "none": "no film with this title and year was found",
                    "error": "the metadata providers could not be reached"}[status]
            return {"status": status, "note": note, "problems": problems}
        return {"status": "matched", "imdb_id": best.get("imdb"), "tmdb_id": best.get("tmdb"),
                "wikidata_id": best.get("qid"), "title": best.get("label"),
                "year": min(best["years"]) if best.get("years") else None, "note": "matched", "problems": problems}

    def wd_entity(self, qid: str) -> dict | None:
        def fetch():
            r = self._wd_api(action="wbgetentities", ids=qid, props="labels|descriptions|claims|sitelinks",
                             languages="en", sitefilter="enwiki")
            e = (r.get("entities") or {}).get(qid)
            if not e or "missing" in e:
                raise LookupError(qid)
            return _slim_entity(e)
        return self.cached("wd-entity", qid, fetch)

    def wd_labels(self, qids: list[str], problems: list) -> dict[str, str]:
        out = {}
        todo = []
        for q in dict.fromkeys(qids):
            hit = self.cache.get(f"wd-labels:{q}")
            if hit and hit[2] and time.time() - hit[1] < TTL["wd-labels"]:
                out[q] = hit[0]
            else:
                todo.append(q)
        for i in range(0, len(todo), 50):
            chunk = todo[i:i + 50]
            try:
                r = self._wd_api(action="wbgetentities", ids="|".join(chunk), props="labels", languages="en|mul",
                                 languagefallback="1")
            except (MetadataError, LookupError) as e:
                problems.append({"provider": "Wikidata", "error": f"labels: {e}"})
                break
            for q in chunk:
                labels = ((r.get("entities") or {}).get(q) or {}).get("labels") or {}
                lab = (labels.get("en") or labels.get("mul") or next(iter(labels.values()), {})).get("value")
                if lab:
                    out[q] = lab
                    self.cache.put(f"wd-labels:{q}", lab)
        return out

    def wd_images(self, qids: list[str], problems: list) -> dict[str, str]:
        """Commons image file (P18) per person: one tiny request each (a person's whole entity can be
        hundreds of KB), cached per person so every film reuses them; at most 3 at a time."""
        from concurrent.futures import ThreadPoolExecutor

        def one(q):
            def fetch():
                r = self._wd_api(action="wbgetclaims", entity=q, property="P18")
                for st in (r.get("claims") or {}).get("P18") or []:
                    v = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                    if isinstance(v, str) and st.get("rank") != "deprecated":
                        return v
                return None
            return q, self.soft("wd-image", q, fetch, problems, "Wikidata")
        if not qids:
            return {}
        with ThreadPoolExecutor(3) as ex:
            return {q: v for q, v in ex.map(one, list(dict.fromkeys(qids))) if v}

    def wd_related(self, kind: str, qid: str, problems: list) -> list[dict]:
        """Films of a series (P179) or by a director (P57): [{qid, title, year, enwiki}], through Wikidata's
        search index (haswbstatement) and light label requests - not the cost-limited SPARQL service. The year
        is read from the item's short description ("2010 film by ..."), so it may be missing; `enwiki` (the
        English Wikipedia article) is where the poster comes from (wiki_thumbs)."""
        prop = {"series": "P179", "director": "P57"}[kind]
        classes = "|".join(f"P31={c}" for c in FILM_CLASSES)

        def fetch():
            r = self._wd_api(action="query", list="search", srsearch=f"haswbstatement:{prop}={qid} haswbstatement:{classes}",
                             srlimit=40, srnamespace=0)
            ids = [h["title"] for h in r.get("query", {}).get("search", []) if re.fullmatch(r"Q\d+", h.get("title", ""))]
            out = []
            for i in range(0, len(ids), 50):
                e = self._wd_api(action="wbgetentities", ids="|".join(ids[i:i + 50]), props="labels|descriptions|sitelinks",
                                 languages="en", sitefilter="enwiki").get("entities") or {}
                for q in ids[i:i + 50]:
                    lab = (((e.get(q) or {}).get("labels") or {}).get("en") or {}).get("value")
                    desc = (((e.get(q) or {}).get("descriptions") or {}).get("en") or {}).get("value") or ""
                    m = re.search(r"\b(?:18|19|20)\d{2}\b", desc)
                    if lab:
                        out.append({"qid": q, "title": lab, "year": int(m.group(0)) if m else None, "imdb": None,
                                    "enwiki": (((e.get(q) or {}).get("sitelinks") or {}).get("enwiki") or {}).get("title")})
            out.sort(key=lambda f: (f["year"] or 9999, f["title"]))
            return out
        # "v2": entries cached before articles were collected have no `enwiki`, so no poster could be found for them
        return self.soft("wd-related", f"v2:{kind}:{qid}", fetch, problems, "Wikidata") or []

    # ------------------------------------------------------------ Wikipedia
    def wiki_summary(self, title: str, problems: list) -> dict | None:
        def fetch():
            r = self._json("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_")))
            return {"extract": r.get("extract"), "image": (r.get("originalimage") or r.get("thumbnail") or {}).get("source"),
                    "url": ((r.get("content_urls") or {}).get("desktop") or {}).get("page"), "title": r.get("title")}
        return self.soft("wiki", title, fetch, problems, "Wikipedia")

    def wiki_thumbs(self, titles: list[str], problems: list) -> dict[str, str]:
        """{article: lead image URL} for several English Wikipedia articles - for a film, its poster - in one
        batched pageimages request for those not cached yet. Each article's answer is cached, "no image" too;
        a failure is noted and not retried for FAIL_TTL_S."""
        out, todo = {}, []
        for t in dict.fromkeys(t for t in titles if t):
            hit = self.cache.get(f"wiki-thumb:{t}")
            if hit and hit[2] and time.time() - hit[1] < TTL["wiki-thumb"]:
                if hit[0]:
                    out[t] = _plain_url(hit[0])
            else:
                todo.append(t)
        if todo and time.monotonic() < self._thumbs_failed:
            return out
        for i in range(0, len(todo), 50):
            chunk = todo[i:i + 50]
            try:
                r = self._json("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                    "action": "query", "prop": "pageimages", "piprop": "thumbnail", "pithumbsize": 330,
                    "pilicense": "any", "redirects": 1, "titles": "|".join(chunk), "format": "json", "formatversion": 2}))
            except (MetadataError, LookupError) as e:
                self._thumbs_failed = time.monotonic() + FAIL_TTL_S
                problems.append({"provider": "Wikipedia", "error": f"posters: {e}", "stale": False})
                break
            q = r.get("query") or {}
            asked = {}                                   # the title Wikipedia answers under -> the title we asked for
            for m in (q.get("normalized") or []) + (q.get("redirects") or []):
                asked[m.get("to")] = asked.get(m.get("from"), m.get("from"))
            found = {asked.get(p.get("title"), p.get("title")): (p.get("thumbnail") or {}).get("source")
                     for p in q.get("pages") or []}
            for t in chunk:
                src = found.get(t)
                src = _plain_url(src) if isinstance(src, str) and src.startswith("https://") else None
                self.cache.put(f"wiki-thumb:{t}", src)
                if src:
                    out[t] = src
        return out

    # ------------------------------------------------------------ IMDb datasets
    def imdb_rating(self, imdb_id: str, problems: list) -> dict | None:
        if not re.fullmatch(r"tt\d{5,10}", imdb_id or ""):
            return None
        hit = self.cache.get(f"imdb:{imdb_id}")
        if hit and hit[2] and time.time() - hit[1] < TTL["imdb"]:
            return hit[0]
        try:
            found = self._imdb_scan({imdb_id})
        except MetadataError as e:
            problems.append({"provider": "IMDb datasets", "error": str(e), "stale": bool(hit and hit[0])})
            return hit[0] if hit else None
        value = found.get(imdb_id)
        self.cache.put(f"imdb:{imdb_id}", value)
        return value

    def _imdb_file(self) -> Path:
        path = self.dir / "imdb" / "title.ratings.tsv.gz"
        try:
            age = time.time() - path.stat().st_mtime
        except FileNotFoundError:
            age = None
        if age is not None and age < IMDB_REFRESH_S:
            return path
        try:
            body = self._get(IMDB_URL, {"Accept": "*/*"})
            if body[:2] != b"\x1f\x8b":
                raise MetadataError("the IMDb dataset is not gzip")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(body)
            os.replace(tmp, path)
        except (MetadataError, LookupError, OSError) as e:
            if age is None:
                raise MetadataError(f"could not download the IMDb ratings dataset: {e}") from None
            log.info("IMDb dataset refresh failed (%s); using the copy from %.1f days ago", e, age / DAY)
        return path

    def _imdb_scan(self, wanted: set[str]) -> dict[str, dict]:
        with self._imdb_lock:
            path = self._imdb_file()
            asof = int(path.stat().st_mtime * 1000)
            out = {}
            try:
                with gzip.open(path, "rt", encoding="utf-8", newline="\n") as f:
                    next(f, None)                                   # header: tconst averageRating numVotes
                    for line in f:
                        tid = line[:line.find("\t")]
                        if tid in wanted:
                            _, avg, votes = line.rstrip("\n").split("\t")
                            out[tid] = {"value": float(avg), "scale": 10, "votes": int(votes), "as_of": asof}
                            if len(out) == len(wanted):
                                break
            except (OSError, EOFError, ValueError) as e:
                raise MetadataError(f"the IMDb ratings dataset is unreadable: {e}") from None
            return out

    # ------------------------------------------------------------ TMDb / OMDb (optional keys)
    _tmdb_host = TMDB_HOSTS[0]

    def _tmdb(self, path: str, **params):
        headers = {}
        if self.keys.tmdb_token:
            headers["Authorization"] = f"Bearer {self.keys.tmdb_token}"
        else:
            params["api_key"] = self.keys.tmdb_key
        # TMDb answers at two addresses of its own; some networks block or cut off one of them. The one that worked is asked first.
        first = self._tmdb_host
        for host in (first, *(h for h in TMDB_HOSTS if h != first)):
            t0 = time.monotonic()
            try:
                out = self._json(f"https://{host}/3{path}?" + urllib.parse.urlencode(params), headers)
                self._tmdb_host = host
                return out
            except MetadataError as e:
                if not str(e).startswith("network"):
                    raise
                failed = e
                log.info("%s did not answer after %.1f s: %s", host, time.monotonic() - t0, e)
        raise failed

    def _tmdb_identify(self, title, year, duration):
        def fetch():
            r = self._tmdb("/search/movie", query=title, include_adult="false", **({"year": year} if year else {}))
            return [{"tmdb": x["id"], "label": x.get("title"), "names": [x.get("title") or "", x.get("original_title") or ""],
                     "years": [y] if (y := _year_of(x.get("release_date"))) else [], "imdb": None, "runtime": None}
                    for x in (r.get("results") or [])[:8]]
        cands = self.cached("tmdb-search", f"{title.lower()}|{year}", fetch) or []
        if not year:
            return None, "none"                         # TMDb search results carry no runtime to confirm with
        best, status = self.choose(cands, title, year, duration)
        if best is not None:
            ext = self.cached("tmdb", f"ext:{best['tmdb']}", lambda: self._tmdb(f"/movie/{best['tmdb']}/external_ids"))
            best = {**best, "imdb": (ext or {}).get("imdb_id")}
        return best, status

    def tmdb_movie(self, tmdb_id: int, problems: list) -> dict | None:
        if not self.keys.tmdb:
            return None
        return self.soft("tmdb", f"movie:{tmdb_id}", lambda: self._tmdb(
            f"/movie/{tmdb_id}", append_to_response="credits,videos,reviews,recommendations,external_ids",
            language="en-US"), problems, "TMDb")

    def tmdb_find(self, imdb_id: str, problems: list) -> int | None:
        if not self.keys.tmdb:
            return None
        r = self.soft("tmdb", f"find:{imdb_id}", lambda: self._tmdb(f"/find/{imdb_id}", external_source="imdb_id"),
                      problems, "TMDb")
        hits = (r or {}).get("movie_results") or []
        return hits[0]["id"] if hits else None

    def tmdb_collection(self, cid: int, problems: list) -> dict | None:
        return self.soft("tmdb", f"collection:{cid}", lambda: self._tmdb(f"/collection/{cid}"), problems, "TMDb")

    def tmdb_directed(self, person_id: int, problems: list) -> list[dict]:
        """Films a person directed, from TMDb (with posters), cached like every TMDb answer."""
        r = self.soft("tmdb", f"person:{person_id}", lambda: self._tmdb(f"/person/{person_id}/movie_credits",
                                                                         language="en-US"), problems, "TMDb")
        return [c for c in (r or {}).get("crew") or [] if c.get("job") == "Director" and c.get("id")]

    def omdb(self, imdb_id: str, problems: list) -> dict | None:
        if not self.keys.omdb_key:
            return None

        def fetch():
            r = self._json("https://www.omdbapi.com/?" + urllib.parse.urlencode({"i": imdb_id, "apikey": self.keys.omdb_key}))
            if r.get("Response") == "False":
                raise LookupError(imdb_id)
            return r
        return self.soft("omdb", imdb_id, fetch, problems, "OMDb")

    def artwork(self, ids: dict) -> tuple[str | None, str | None]:
        """(poster, backdrop) URLs of an identified film, cheaply: TMDb's with a key, else its Wikipedia poster."""
        problems: list = []
        tmdb_id = ids.get("tmdb_id")
        if self.keys.tmdb and (tmdb_id or ids.get("imdb_id")):
            tm = self.tmdb_movie(tmdb_id or self.tmdb_find(ids["imdb_id"], problems), problems) \
                if (tmdb_id or ids.get("imdb_id")) else None
            if tm and tm.get("poster_path"):
                return (f"https://image.tmdb.org/t/p/w780{tm['poster_path']}",
                        f"https://image.tmdb.org/t/p/w1280{tm['backdrop_path']}" if tm.get("backdrop_path") else None)
        if ids.get("wikidata_id"):
            try:
                ent = self.wd_entity(ids["wikidata_id"]) or {}
            except Stale as s:
                ent = s.value or {}
            wiki = self.wiki_summary(ent["enwiki"], problems) if ent.get("enwiki") else None
            if wiki and wiki.get("image"):
                return wiki["image"], None
        return None, None

    # ------------------------------------------------------------ the page
    def details(self, ids: dict, fallback: dict | None = None, in_library=None) -> dict:
        """Everything the film page shows, assembled from whatever answers. `ids`: imdb_id, tmdb_id,
        wikidata_id (any may be None); `fallback`: what the playing source said (MovieBox), used only
        where nothing better exists; `in_library(imdb_id) -> work id | None` links related films."""
        problems: list = []
        fb = fallback or {}
        imdb_id, tmdb_id, qid = ids.get("imdb_id"), ids.get("tmdb_id"), ids.get("wikidata_id")
        ent = None
        if qid:
            try:
                ent = self.wd_entity(qid)
            except Stale as s:
                ent = s.value
                problems.append({"provider": "Wikidata", "error": str(s.error), "stale": s.value is not None})
        ent = ent or {}
        imdb_id = imdb_id or ent.get("imdb")
        tmdb_id = tmdb_id or ent.get("tmdb")
        if not tmdb_id and imdb_id:
            tmdb_id = self.tmdb_find(imdb_id, problems)
        tm = self.tmdb_movie(tmdb_id, problems) if tmdb_id else None
        om = self.omdb(imdb_id, problems) if imdb_id else None
        wiki = self.wiki_summary(ent["enwiki"], problems) if ent.get("enwiki") else None

        labels = self.wd_labels(ent.get("refs", []), problems) if ent else {}
        L = lambda q: labels.get(q)  # noqa: E731

        out: dict = {"ids": {"imdb_id": imdb_id, "tmdb_id": tmdb_id, "wikidata_id": qid}}
        out["title"] = (tm or {}).get("title") or ent.get("label") or fb.get("title")
        out["original_title"] = (tm or {}).get("original_title") or ent.get("original_title")
        rd = (tm or {}).get("release_date") or ent.get("release_date")
        out["release_date"] = rd or None
        out["year"] = _year_of(rd) or fb.get("year")
        out["tagline"] = (tm or {}).get("tagline") or fb.get("tagline") or None

        # synopsis: TMDb's overview (written as one), else the Wikipedia article's lead, else the source's
        if tm and tm.get("overview"):
            out["synopsis"] = {"text": tm["overview"], "source": "TMDb", "url": f"https://www.themoviedb.org/movie/{tmdb_id}"}
        elif wiki and wiki.get("extract"):
            out["synopsis"] = {"text": wiki["extract"], "source": "Wikipedia", "url": wiki.get("url"),
                               "license": "CC BY-SA 4.0"}
        elif fb.get("description"):
            out["synopsis"] = {"text": fb["description"], "source": fb.get("source_name") or "MovieBox", "url": None}
        else:
            out["synopsis"] = None

        # artwork: TMDb, else the Wikipedia article's poster, else the source's
        poster = backdrop = None
        if tm and tm.get("poster_path"):
            poster = f"https://image.tmdb.org/t/p/w780{tm['poster_path']}"
        elif wiki and wiki.get("image"):
            poster = wiki["image"]
        if tm and tm.get("backdrop_path"):
            backdrop = f"https://image.tmdb.org/t/p/w1280{tm['backdrop_path']}"
        out["poster_url"], out["backdrop_url"] = poster, backdrop
        out["artwork_source"] = "TMDb" if tm and tm.get("poster_path") else ("Wikipedia" if poster else None)

        # people
        credits = (tm or {}).get("credits") or {}
        if credits.get("crew") or credits.get("cast"):
            crew = credits.get("crew") or []
            out["directors"] = [{"name": c["name"], "job": c.get("job") or "Director", "image": self._tmdb_img(c.get("profile_path"), 185)}
                                for c in crew if c.get("job") == "Director"]
            out["directing"] = [{"name": c["name"], "job": c.get("job")} for c in crew
                                if c.get("department") == "Directing" and c.get("job") != "Director"][:6]
            out["cast"] = [{"name": c["name"], "character": c.get("character") or None,
                            "image": self._tmdb_img(c.get("profile_path"), 185)}
                           for c in sorted(credits.get("cast") or [], key=lambda c: c.get("order", 999))[:18]]
            out["people_source"] = "TMDb"
        elif ent:
            cast_ids = [c["id"] for c in ent.get("cast", [])][:18]
            imgs = self.wd_images(cast_ids + ent.get("directors", [])[:4], problems)
            out["directors"] = [{"name": L(d), "job": "Director", "image": self.images.register(commons_thumb(imgs.get(d)))}
                                for d in ent.get("directors", []) if L(d)]
            out["directing"] = []
            out["cast"] = [{"name": L(c["id"]), "character": c.get("character") or (L(c["role"]) if c.get("role") else None),
                            "image": self.images.register(commons_thumb(imgs.get(c["id"])))}
                           for c in ent.get("cast", [])[:18] if L(c["id"])]
            out["people_source"] = "Wikidata" + (" · photos: Wikimedia Commons" if imgs else "")
        else:
            out["directors"] = [{"name": n.strip(), "job": "Director", "image": None}
                                for n in (fb.get("director") or "").split(",") if n.strip()]
            out["directing"] = []
            out["cast"] = [{"name": n.strip(), "character": None, "image": None}
                           for n in (fb.get("stars") or "").split(",") if n.strip()][:18]
            out["people_source"] = fb.get("source_name") if out["directors"] or out["cast"] else None
        for p in out["directors"]:
            if isinstance(p.get("image"), str) and p["image"].startswith("https://"):
                p["image"] = self.images.register(p["image"])
        for p in out["cast"]:
            if isinstance(p.get("image"), str) and p["image"].startswith("https://"):
                p["image"] = self.images.register(p["image"])

        # facts
        if tm:
            out["genres"] = [g["name"] for g in tm.get("genres") or []]
            out["runtime_minutes"] = tm.get("runtime") or None
            out["languages"] = [x.get("english_name") or x.get("name") for x in tm.get("spoken_languages") or []]
            out["original_language"] = tm.get("original_language")
            out["countries"] = [c["name"] for c in tm.get("production_countries") or []]
            out["companies"] = [c["name"] for c in tm.get("production_companies") or []][:8]
            out["facts_source"] = "TMDb"
        elif ent:
            out["genres"] = [L(g) for g in ent.get("genres", []) if L(g)]
            out["runtime_minutes"] = round(ent["runtime"] / 60) if ent.get("runtime") else None
            out["languages"] = [L(x) for x in ent.get("languages", []) if L(x)]
            out["original_language"] = out["languages"][0] if out["languages"] else None
            out["countries"] = [L(x) for x in ent.get("countries", []) if L(x)]
            out["companies"] = [L(x) for x in ent.get("companies", []) if L(x)][:8]
            out["facts_source"] = "Wikidata"
        else:
            out["genres"] = list(fb.get("genres") or [])
            out["runtime_minutes"] = None
            out["languages"], out["original_language"], out["countries"], out["companies"] = [], None, [], []
            out["facts_source"] = fb.get("source_name") if out["genres"] else None

        # trailer: TMDb's official YouTube trailer, else one Wikidata marks as a trailer
        out["trailer"] = None
        vids = [v for v in ((tm or {}).get("videos") or {}).get("results") or [] if v.get("site") == "YouTube"
                and v.get("type") == "Trailer" and re.fullmatch(r"[\w-]{6,20}", v.get("key") or "")]
        vids.sort(key=lambda v: (not v.get("official"), v.get("published_at") or ""))
        yt = vids[0]["key"] if vids else ent.get("trailer")
        if yt:
            out["trailer"] = {"url": f"https://www.youtube.com/watch?v={yt}", "name": vids[0]["name"] if vids else "Trailer",
                              "thumbnail": self.images.register(f"https://i.ytimg.com/vi/{yt}/hqdefault.jpg"),
                              "source": "TMDb" if vids else "Wikidata", "site": "YouTube"}

        # reviews: TMDb's (with its key); otherwise links to where reviews are
        links = self._links(imdb_id, tmdb_id, qid, ent, wiki, om)
        out["links"] = links
        revs = ((tm or {}).get("reviews") or {}).get("results") or []
        out["reviews"] = {
            "items": [{"author": r.get("author") or (r.get("author_details") or {}).get("username"),
                       "excerpt": _excerpt(r.get("content")), "url": r.get("url"), "source": "TMDb",
                       "rating": (r.get("author_details") or {}).get("rating"), "rating_scale": 10,
                       "created_at": r.get("created_at")} for r in revs[:4] if r.get("content")],
            "source": "TMDb" if tm else None,
            "note": None if tm else ("Review excerpts come from TMDb, which needs an API key (config\\metadata.toml)."
                                     if not self.keys.tmdb else "TMDb has no reviews for this film."),
            "elsewhere": [x for x in (
                {"label": "Letterboxd reviews", "url": links["letterboxd"] + "reviews/"} if links.get("letterboxd") else None,
                {"label": "Rotten Tomatoes reviews", "url": links["rotten_tomatoes"] + "/reviews"} if links.get("rotten_tomatoes") else None,
                {"label": "IMDb user reviews", "url": f"https://www.imdb.com/title/{imdb_id}/reviews/"} if imdb_id else None) if x]}

        # related films
        out["related"] = self._related(ent, tm, problems, in_library, L)

        # ratings
        out["ratings"] = self._ratings(imdb_id, tmdb_id, ent, tm, om, fb, links, problems, L)
        out["weighted"] = ratings_mod.weighted({k: out["ratings"][k] if out["ratings"][k]["status"] == "ok" else None
                                                for k in ratings_mod.WEIGHTS})
        out["tmdb_used"] = bool(tm) or any(g["source"] == "TMDb" for g in out["related"])

        out["providers"] = self._provider_status(ent, wiki, tm, om, imdb_id, problems, out["ratings"]["letterboxd"])
        out["problems"] = problems
        out["stale"] = any(p.get("stale") for p in problems)
        out["fetched_at"] = int(time.time() * 1000)
        return out

    def _tmdb_img(self, path, width):
        return f"https://image.tmdb.org/t/p/w{width}{path}" if path else None

    @staticmethod
    def _links(imdb_id, tmdb_id, qid, ent, wiki, om) -> dict:
        lb = ent.get("letterboxd")
        rt = ent.get("rotten_tomatoes")
        rt_url = None
        if rt and re.fullmatch(r"m/[\w-]+", rt):
            rt_url = f"https://www.rottentomatoes.com/{rt}"
        elif om and str(om.get("tomatoURL") or "").startswith("https://www.rottentomatoes.com/"):
            rt_url = om["tomatoURL"].rstrip("/")
        return {"letterboxd": f"https://letterboxd.com/film/{lb}/" if lb and re.fullmatch(r"[\w-]+", lb)
                else (f"https://letterboxd.com/imdb/{imdb_id}/" if imdb_id
                      else (f"https://letterboxd.com/tmdb/{tmdb_id}/" if tmdb_id else None)),
                "imdb": f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
                "rotten_tomatoes": rt_url,
                "tmdb": f"https://www.themoviedb.org/movie/{tmdb_id}" if tmdb_id else None,
                "wikidata": f"https://www.wikidata.org/wiki/{qid}" if qid else None,
                "wikipedia": (wiki or {}).get("url")}

    def _related(self, ent, tm, problems, in_library, L) -> list[dict]:
        """Rails of other films: the TMDb collection (else the Wikidata series), more by the director (TMDb
        with a key, else Wikidata) and TMDb's recommendations. Every item carries a poster when its provider
        has one: TMDb's poster path, or for Wikidata items the lead image of their Wikipedia article (one
        batched, cached request for all rails). An item without one keeps poster None (the page draws a
        title card)."""
        groups = []

        def item(title, year, imdb=None, poster=None, tmdb=None, qid=None):
            wid = None
            if in_library:
                wid = ((in_library(imdb) if imdb else None) or (in_library(qid) if qid else None)
                       or (in_library(f"tmdb:{tmdb}") if tmdb else None))
            return {"title": title, "year": year, "imdb_id": imdb, "poster": self.images.register(poster) if poster else None,
                    "work_id": wid,
                    "url": f"https://www.imdb.com/title/{imdb}/" if imdb else (f"https://www.themoviedb.org/movie/{tmdb}" if tmdb
                                                                               else (f"https://www.wikidata.org/wiki/{qid}" if qid else None))}
        own = (ent or {}).get("qid")
        col = (tm or {}).get("belongs_to_collection")
        if col:
            c = self.tmdb_collection(col["id"], problems)
            parts = sorted((c or {}).get("parts") or [], key=lambda p: p.get("release_date") or "9999")
            items = [item(p.get("title"), _year_of(p.get("release_date")), None,
                          self._tmdb_img(p.get("poster_path"), 342), p.get("id")) for p in parts if p.get("id") != (tm or {}).get("id")]
            if items:
                groups.append({"kind": "franchise", "title": col.get("name") or "Collection", "source": "TMDb", "items": items[:12]})
        crew_dirs = [c for c in ((tm or {}).get("credits") or {}).get("crew") or [] if c.get("job") == "Director" and c.get("id")]
        for d in list({c["id"]: c for c in crew_dirs}.values())[:2]:
            seen, films = {(tm or {}).get("id")}, []
            for f in sorted(self.tmdb_directed(d["id"], problems), key=lambda f: f.get("release_date") or "", reverse=True):
                if f["id"] not in seen:
                    seen.add(f["id"])
                    films.append(f)
            same = next((g for g in groups if g["kind"] == "director" and g["ids"] == [f["id"] for f in films[:12]]), None)
            if same is not None:                         # a directing duo: one rail for both
                same["title"] += f" and {d.get('name') or 'co-director'}"
            elif films:
                groups.append({"kind": "director", "title": f"More by {d.get('name') or 'the director'}", "source": "TMDb",
                               "ids": [f["id"] for f in films[:12]],
                               "items": [item(f.get("title"), _year_of(f.get("release_date")), None,
                                              self._tmdb_img(f.get("poster_path"), 342), f["id"]) for f in films[:12]]})
        if ent:
            wd = []                                      # (group, films) from Wikidata, posters filled in below
            for s in ent.get("series", [])[:1]:
                if any(g["kind"] == "franchise" for g in groups):
                    break
                films = [f for f in self.wd_related("series", s, problems) if f["qid"] != own]
                if films:
                    wd.append(({"kind": "franchise", "title": L(s) or "Series", "source": "Wikidata"}, films[:12]))
            for d in ent.get("directors", [])[:2] if not any(g["kind"] == "director" for g in groups) else []:
                films = [f for f in self.wd_related("director", d, problems) if f["qid"] != own]
                films.sort(key=lambda f: -(f["year"] or 0))
                same = next((g for g, fs in wd if g["kind"] == "director" and [f["qid"] for f in fs] == [f["qid"] for f in films[:12]]), None)
                if same is not None:                     # a directing duo: one rail for both
                    same["title"] += f" and {L(d) or 'co-director'}"
                elif films:
                    wd.append(({"kind": "director", "title": f"More by {L(d) or 'the director'}", "source": "Wikidata"},
                               films[:12]))
            thumbs = self.wiki_thumbs([f.get("enwiki") for _, films in wd for f in films], problems) if wd else {}
            for g, films in wd:
                groups.append({**g, "poster_source": "Wikipedia" if any(f.get("enwiki") in thumbs for f in films) else None,
                               "items": [item(f["title"], f["year"], poster=thumbs.get(f.get("enwiki")), qid=f["qid"])
                                         for f in films]})
        recs = ((tm or {}).get("recommendations") or {}).get("results") or []
        if recs:
            groups.append({"kind": "similar", "title": "Similar films", "source": "TMDb",
                           "items": [item(r.get("title"), _year_of(r.get("release_date")), None,
                                          self._tmdb_img(r.get("poster_path"), 342), r.get("id")) for r in recs[:12]]})
        groups.sort(key=lambda g: ("franchise", "director", "similar").index(g["kind"]))
        for g in groups:
            g.pop("ids", None)
        return groups

    def _ratings(self, imdb_id, tmdb_id, ent, tm, om, fb, links, problems, L) -> dict:
        """Each provider's own rating, labelled with where it came from; one provider's number never stands in
        for another's. Letterboxd's comes as its official embed (the browser shows it; nothing here reads it)."""
        scores = ent.get("scores", []) if ent else []

        def recorded(source_word, method_words=None, exclude_words=None):
            best = None
            for s in scores:
                by, method = (L(s.get("by")) or "").lower(), (L(s.get("method")) or "").lower()
                if source_word not in by:
                    continue
                if method_words and not any(w in method for w in method_words):
                    continue
                if exclude_words and any(w in method for w in exclude_words):
                    continue
                if best is None or (s.get("at") or "") > (best.get("at") or ""):
                    best = s
            return best

        def unavailable(label, note, url=None):
            return {"status": "unavailable", "label": label, "value": None, "scale": None, "display": None,
                    "note": note, "url": url, "via": None, "as_of": None, "dated": False, "embed": None}

        def ok(label, value, scale, via, url, as_of=None, votes=None, display=None, dated=False, note=None):
            disp = display or (f"{value:g}%" if scale == 100 else f"{value:g}/{scale:g}")
            return {"status": "ok", "label": label, "value": value, "scale": scale, "display": disp, "via": via,
                    "url": url, "as_of": as_of, "votes": votes, "note": note, "dated": dated, "embed": None}

        def from_record(label, rec, scale_ok, url):
            sc = parse_score(rec["value"]) if rec else None
            if sc and sc[1] == scale_ok:
                dated = recorded_dated(rec.get("at"))
                return ok(label, sc[0], sc[1], "Wikidata (recorded value)", url, rec.get("at"), dated=dated,
                          note=("Recorded on Wikidata " + ("without a date" if not rec.get("at") else "over a year ago")
                                + "; the current score may differ.") if dated else None)
            return None
        out = {}
        # Letterboxd: its official ratings embed (chart + weighted average), by TMDB id, else IMDb id, else slug
        emb = letterboxd_embed(tmdb_id, imdb_id, ent.get("letterboxd") if ent else None)
        if emb:
            out["letterboxd"] = {**unavailable("Letterboxd", "Letterboxd's own ratings chart and weighted average, loaded "
                                               "by your browser from Letterboxd.", links.get("letterboxd")),
                                 "status": "embed", "scale": 5.0, "via": "Letterboxd embed", "embed": emb}
        else:
            out["letterboxd"] = unavailable("Letterboxd", "No TMDB, IMDb or Letterboxd id is known for this film, so "
                                            "Letterboxd's ratings chart cannot be shown.", links.get("letterboxd"))
        # IMDb: the official dataset, else OMDb, else a value recorded on Wikidata, else what the source listed
        imdb = self.imdb_rating(imdb_id, problems) if imdb_id else None
        if imdb:
            out["imdb"] = ok("IMDb", imdb["value"], 10.0, "IMDb datasets", links.get("imdb"), imdb.get("as_of"), imdb.get("votes"))
        elif om and re.fullmatch(r"\d+(\.\d+)?", str(om.get("imdbRating") or "")):
            out["imdb"] = ok("IMDb", float(om["imdbRating"]), 10.0, "OMDb", links.get("imdb"),
                             votes=int(str(om.get("imdbVotes") or "0").replace(",", "") or 0) or None)
        else:
            out["imdb"] = from_record("IMDb", recorded("imdb"), 10.0, links.get("imdb"))
            if out["imdb"] is None and re.fullmatch(r"\d+(\.\d+)?", str(fb.get("imdb_rating") or "").strip()) \
                    and 0 < float(fb["imdb_rating"]) <= 10:
                out["imdb"] = ok("IMDb", float(fb["imdb_rating"]), 10.0, f"as listed by {fb.get('source_name') or 'MovieBox'}",
                                 links.get("imdb"))
            out["imdb"] = out["imdb"] or unavailable("IMDb", "No IMDb rating was found for this film." if imdb_id else
                                                     "The film's IMDb id is not known, so its rating cannot be looked up.",
                                                     links.get("imdb"))
        # Rotten Tomatoes: Tomatometer (critics) and audience score, never one for the other
        rt_url = links.get("rotten_tomatoes")
        tomato = None
        for r in (om or {}).get("Ratings") or []:
            if r.get("Source") == "Rotten Tomatoes":
                sc = parse_score(r.get("Value"))
                if sc and sc[1] == 100:
                    tomato = ok("Rotten Tomatoes Tomatometer", sc[0], 100.0, "OMDb", rt_url)
        tomato = tomato or from_record("Rotten Tomatoes Tomatometer",
                                       recorded("rotten tomatoes", exclude_words=("audience", "popcorn")), 100.0, rt_url)
        out["rt_tomatometer"] = tomato or unavailable(
            "Rotten Tomatoes Tomatometer", "Rotten Tomatoes has no public API; no permitted source has a Tomatometer "
            "for this film" + ("" if self.keys.omdb_key else " (an OMDb key adds current scores)") + ".", rt_url)
        out["rt_audience"] = from_record("Rotten Tomatoes audience score",
                                         recorded("rotten tomatoes", method_words=("audience", "popcorn")), 100.0, rt_url) \
            or unavailable("Rotten Tomatoes audience score",
                           "No permitted source has the audience score (Popcornmeter) for this film.", rt_url)
        # TMDB's own user score: a separate source, never a substitute for Letterboxd or Rotten Tomatoes
        va, vc = (tm or {}).get("vote_average"), (tm or {}).get("vote_count")
        if isinstance(va, (int, float)) and not isinstance(va, bool) and 0 <= va <= 10 and isinstance(vc, int) and vc > 0:
            out["tmdb"] = ok("TMDB user score", round(float(va), 1), 10.0, "TMDb", links.get("tmdb"), votes=vc)
        else:
            out["tmdb"] = unavailable("TMDB user score", "TMDB has no user score for this film yet." if tm else
                                      "TMDB's user score needs a TMDb key (config\\metadata.toml)." if not self.keys.tmdb
                                      else "TMDB could not be asked for this film.", links.get("tmdb"))
        return out

    def _provider_status(self, ent, wiki, tm, om, imdb_id, problems, letterboxd) -> list[dict]:
        failed = {p["provider"] for p in problems}

        def st(name, used, configured=True, note=None):
            if not configured:
                return {"name": name, "status": "not_configured", "note": note}
            if name in failed:
                return {"name": name, "status": "error", "note": next(p["error"] for p in problems if p["provider"] == name)}
            return {"name": name, "status": "ok" if used else "no_data", "note": note}
        return [st("Wikidata", bool(ent)), st("Wikipedia", bool(wiki)),
                st("IMDb datasets", bool(imdb_id), note="ratings: personal, non-commercial use"),
                st("TMDb", bool(tm), self.keys.tmdb, "add a TMDb key in config\\metadata.toml for photos, trailers, reviews"),
                st("OMDb", bool(om), bool(self.keys.omdb_key), "add an OMDb key in config\\metadata.toml for current scores"),
                {"name": "Letterboxd", "status": "embed", "note": "official ratings embed, loaded by your browser "
                 "(not read by this site)"} if letterboxd["status"] == "embed" else
                {"name": "Letterboxd", "status": "unavailable", "note": "no film id known for its ratings embed; linked only"},
                {"name": "Rotten Tomatoes", "status": "unavailable", "note": "no public API; Tomatometer via OMDb (key), "
                 "otherwise values recorded on Wikidata, shown with their date"}]


def _slim_entity(e: dict) -> dict:
    """The parts of a Wikidata film entity the page uses (the full entity can be ~1 MB)."""
    claims = e.get("claims") or {}

    def statements(p):
        return [s for s in claims.get(p, []) if s.get("rank") != "deprecated"
                and (s.get("mainsnak") or {}).get("snaktype") == "value"]

    def val(s):
        return s["mainsnak"]["datavalue"]["value"]

    def item_ids(p):
        out = []
        for s in statements(p):
            v = val(s)
            if isinstance(v, dict) and v.get("id"):
                out.append(v["id"])
        return out

    def first_str(p):
        for s in statements(p):
            v = val(s)
            if isinstance(v, str):
                return v
        return None

    def qual(s, p):
        for q in (s.get("qualifiers") or {}).get(p, []):
            if q.get("snaktype") == "value":
                return q["datavalue"]["value"]
        return None
    dates = sorted(val(s)["time"].lstrip("+")[:10] for s in statements("P577") if isinstance(val(s), dict) and "time" in val(s))
    runtime = None
    for s in statements("P2047"):
        v = val(s)
        try:
            amount = float(v["amount"])
        except (KeyError, TypeError, ValueError):
            continue
        unit = (v.get("unit") or "").rsplit("/", 1)[-1]
        runtime = amount * {"Q7727": 60, "Q25235": 3600, "Q11574": 1}.get(unit, 60)
        break
    cast = []
    for s in statements("P161"):
        v = val(s)
        if isinstance(v, dict) and v.get("id"):
            role = qual(s, "P453")
            cast.append({"id": v["id"], "role": role.get("id") if isinstance(role, dict) else None,
                         "character": qual(s, "P4633") if isinstance(qual(s, "P4633"), str) else None})
    scores = []
    for s in statements("P444"):
        v = val(s)
        if not isinstance(v, str):
            continue
        by, method, at = qual(s, "P447"), qual(s, "P459"), qual(s, "P585")
        scores.append({"value": v, "by": by.get("id") if isinstance(by, dict) else None,
                       "method": method.get("id") if isinstance(method, dict) else None,
                       "at": at.get("time", "").lstrip("+")[:10] if isinstance(at, dict) else None})
    trailer = None
    for s in statements("P1651"):
        role = qual(s, "P3831")
        if isinstance(role, dict) and role.get("id") == "Q622550" and isinstance(val(s), str):
            trailer = val(s)
            break
    original = None
    for s in statements("P1476"):
        v = val(s)
        if isinstance(v, dict) and v.get("text"):
            original = v["text"]
            break
    out = {
        "qid": e.get("id"), "label": ((e.get("labels") or {}).get("en") or {}).get("value"),
        "description": ((e.get("descriptions") or {}).get("en") or {}).get("value"),
        "original_title": original, "release_date": dates[0] if dates else None, "runtime": runtime,
        "years": sorted({int(d[:4]) for d in dates if d[:4].isdigit()}),
        "imdb": first_str("P345"), "tmdb": int(t) if (t := first_str("P4947")) and t.isdigit() else None,
        "letterboxd": first_str("P6127"), "rotten_tomatoes": first_str("P1258"), "trailer": trailer,
        "directors": item_ids("P57"), "cast": cast, "genres": item_ids("P136"), "countries": item_ids("P495"),
        "languages": item_ids("P364"), "companies": item_ids("P272"), "series": item_ids("P179"), "scores": scores,
        "enwiki": ((e.get("sitelinks") or {}).get("enwiki") or {}).get("title"),
    }
    refs = set(out["directors"] + out["genres"] + out["countries"] + out["languages"] + out["companies"] + out["series"])
    refs |= {c["id"] for c in cast[:18]} | {c["role"] for c in cast[:18] if c["role"]}
    refs |= {s["by"] for s in scores if s["by"]} | {s["method"] for s in scores if s["method"]}
    out["refs"] = sorted(refs)
    return out
