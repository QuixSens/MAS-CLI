"""OlaMovies: which files a post offers for a film or an episode, as links to open in the browser.

OlaMovies (a Next.js site) lists each post's files with their exact file name and size. A file's link here is
its post page with `#dl-<item id>`: the page opens that file's tab and scrolls to it (it reads the hash on load).
The site's own button there opens `<site>/embed/links/<button id>` in an in-page frame (its "Link generator"):
/api/links/view/<id> answers with the file and a 20 s wait (with ad probes), after which the frame hands over the
file's OMDrive page. Opened on its own, that link page goes to the site's home page when it closes (Esc, a click
outside it, the login round trip), so it is not linked directly. There the
viewer signs in with Google and can transfer the file to their own Drive; OMDrive holds the visitor 10-18 s more
and asks for a Cloudflare Turnstile check, and every action costs the account's credits. All of that stays in the
browser: nothing here signs in, waits out a hold or passes a check; it only finds the links.

The items' own `url` (`https://links.ol-am.top/<id>`) is an older gate that answered Cloudflare 522 for every
request on 2026-12-09/10; the site's button does not use it. Old numeric ids (Panchayat S1-S3) work the same way.

The main site moves between domains; `olamovies.dad/current.php` names the current one.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

LANDING = "https://olamovies.dad/current.php"
DEFAULT_BASE = "https://v7.olamovies.mov"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
TIMEOUT_S = 25
MAX_BODY = 8 * 2**20
BASE_TTL_S = 6 * 3600
POST_TTL_S = 30 * 60
_BTN_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")       # the site's own check (module 72244)


class OlaError(Exception):
    pass


def _fetch(url: str, *, tries: int = 3) -> str:
    """GET with retries: these hosts drop a connection now and then (seen 2026-12-09)."""
    last: Exception | None = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.8",
                                                   "Accept-Language": "en-US,en;q=0.9"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:    # noqa: S310 - https only, checked by callers
                body = r.read(MAX_BODY + 1)
                if len(body) > MAX_BODY:
                    raise OlaError("the page is too large")
                return body.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = OlaError(f"HTTP {e.code}")
            if e.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = OlaError(f"network: {getattr(e, 'reason', e)}")
        time.sleep(0.6 * (attempt + 1))
    raise last or OlaError("no answer")


def _https_base(text: str) -> str | None:
    """The main site's origin from current.php's answer, or None for anything else."""
    url = (text or "").strip().splitlines()[0].strip() if (text or "").strip() else ""
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not host or not re.search(r"(^|\.)ola?movies\.|(^|\.)ol-am\.", host):
        return None
    return f"https://{host}"


def flight_text(html: str) -> str:
    """The page's React Server Component payload (`self.__next_f.push([1,"..."])` chunks), decoded and joined."""
    out = []
    for m in re.finditer(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', html):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            continue
    return "".join(out)


def _objects_at(text: str, marker: str) -> list[dict]:
    """Every JSON object in `text` that starts with `marker` (e.g. '{"id":"itm_')."""
    dec = json.JSONDecoder()
    found = []
    i = text.find(marker)
    while i != -1:
        try:
            obj, end = dec.raw_decode(text, i)
            found.append(obj)
            i = text.find(marker, end)
        except ValueError:
            i = text.find(marker, i + 1)
    return found


def norm(title: str) -> str:
    t = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    t = t.replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def search_hits(html: str) -> list[dict]:
    """Search result cards: {post_id, path, name, year, series}."""
    seen, hits = set(), []
    for o in _objects_at(flight_text(html), '{"postId":'):
        path = o.get("href")
        if not isinstance(path, str) or not re.fullmatch(r"/(movies|tv-series)/[a-z0-9-]+", path) or path in seen:
            continue
        seen.add(path)
        hits.append({"post_id": o.get("postId"), "path": path, "name": str(o.get("name") or ""),
                     "year": str(o.get("year") or "")[:4], "series": path.startswith("/tv-series/")})
    return hits


def pick_post(hits: list[dict], title: str, year: int | None, series: bool) -> dict | None:
    """The hit for this title: same name (normalised), same kind; the year decides between several,
    and for a series the year of the first season may differ from ours, so it only ranks."""
    want = norm(title)
    best, best_score = None, -1
    for h in hits:
        if h["series"] != series or norm(h["name"]) != want:
            continue
        y = int(h["year"]) if h["year"].isdigit() else None
        if not series and year and y and abs(y - year) > 1:
            continue
        score = 2 if (year and y == year) else 1
        if score > best_score:
            best, best_score = h, score
    return best


_SXE = re.compile(r"(?i)\bS(\d{1,2})[ ._-]?E(\d{1,3})\b")
_SEASON = re.compile(r"(?i)\b(?:S|Season[ ._-]?)(\d{1,2})\b")


def post_files(html: str) -> list[dict]:
    """Every downloadable file of a post: {filename, size, quality, group, label, btn, episode}."""
    out, seen = [], set()
    for o in _objects_at(flight_text(html), '{"id":"itm_'):
        btn, name = str(o.get("btnId") or ""), o.get("filename")
        if not _BTN_ID.fullmatch(btn) or not isinstance(name, str) or not name or o.get("broken") or btn in seen:
            continue
        seen.add(btn)
        face = o.get("face") if isinstance(o.get("face"), dict) else {}
        ep = o.get("episode")
        q = face.get("quality") or (re.search(r"(?i)\b(2160p|1080p|720p|576p|480p|4K)\b", name) or [None])[0]
        out.append({"filename": name, "size": str(o.get("filesize") or "") or None,
                    "quality": q or None, "group": face.get("group") or None,
                    "label": str(o.get("label") or ""), "btn": btn, "item": str(o.get("id") or ""),
                    "episode": int(ep) if isinstance(ep, (int, str)) and str(ep).isdigit() else None})
    return out


def for_episode(files: list[dict], season: int, episode: int) -> list[dict]:
    """The files of one episode, then the packs (zip / whole season) that contain it."""
    eps, packs = [], []
    for f in files:
        name = f["filename"]
        m = _SXE.search(name)
        if m:
            if int(m.group(1)) == season and int(m.group(2)) == episode:
                eps.append(f)
            continue
        s = _SEASON.search(name)
        if s and int(s.group(1)) == season and (name.lower().endswith((".zip", ".rar", ".7z")) or f["episode"] is None):
            packs.append({**f, "pack": True})
    return eps + packs


_RES = {"2160p": 2160, "4k": 2160, "1080p": 1080, "720p": 720, "576p": 576, "480p": 480}


def _height(f: dict) -> int:
    for k in (f.get("quality") or "", f["filename"]):
        for word, h in _RES.items():
            if word in k.lower():
                return h
    return 0


def _bytes(size: str | None) -> float:
    m = re.match(r"([\d.]+)\s*([KMGT]?B)", size or "", re.I)
    if not m:
        return 0.0
    return float(m.group(1)) * {"B": 1, "KB": 2**10, "MB": 2**20, "GB": 2**30, "TB": 2**40}[m.group(2).upper()]


class OlaMovies:
    def __init__(self, state_file: Path, fetch=_fetch, clock=time.monotonic):
        self.state_file = state_file
        self.fetch = fetch
        self.clock = clock
        self._lock = threading.Lock()
        self._base: tuple[float, str] | None = None
        self._posts: dict[str, tuple[float, list[dict]]] = {}
        self._finds: dict[tuple, tuple[float, dict | None]] = {}

    def base(self) -> str:
        with self._lock:
            if self._base and self.clock() - self._base[0] < BASE_TTL_S:
                return self._base[1]
        found = None
        try:
            found = _https_base(self.fetch(LANDING))
        except OlaError as e:
            log.info("olamovies: current.php: %s", e)
        if found:
            try:
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
                self.state_file.write_text(json.dumps({"base": found}), encoding="utf-8")
            except OSError:
                pass
        else:
            try:
                found = _https_base(json.loads(self.state_file.read_text(encoding="utf-8")).get("base", ""))
            except (OSError, ValueError, AttributeError):
                found = None
        found = found or DEFAULT_BASE
        with self._lock:
            self._base = (self.clock(), found)
        return found

    def find(self, title: str, year: int | None, series: bool) -> dict | None:
        key = (norm(title), year, series)
        with self._lock:
            hit = self._finds.get(key)
            if hit and self.clock() - hit[0] < POST_TTL_S:
                return hit[1]
        base = self.base()
        html = self.fetch(f"{base}/search?q={urllib.parse.quote(title)}")
        post = pick_post(search_hits(html), title, year, series)
        if post:
            post = {**post, "url": base + post["path"]}
        with self._lock:
            self._finds[key] = (self.clock(), post)
        return post

    def files_of(self, post: dict) -> list[dict]:
        with self._lock:
            hit = self._posts.get(post["url"])
            if hit and self.clock() - hit[0] < POST_TTL_S:
                return hit[1]
        files = post_files(self.fetch(post["url"]))
        with self._lock:
            if len(self._posts) > 200:
                self._posts.clear()
            self._posts[post["url"]] = (self.clock(), files)
        return files

    def lookup(self, title: str, year: int | None, series: bool, season: int, episode: int) -> dict:
        """{"post": {name, year, url} | None, "files": [...]} for a film (season 0) or one episode."""
        post = self.find(title, year, series)
        if post is None:
            return {"post": None, "files": []}
        files = self.files_of(post)
        if series:
            files = for_episode(files, season, episode)
        files = sorted(files, key=lambda f: (bool(f.get("pack")), -_height(f), -_bytes(f["size"])))
        return {"post": {"name": post["name"], "year": post["year"], "url": post["url"]},
                "files": [{**{k: f.get(k) for k in ("filename", "size", "quality", "group", "pack")},
                           "url": post["url"] + (f"#dl-{f['item']}" if re.fullmatch(r"itm_[a-z0-9]{4,20}", f["item"]) else "")}
                          for f in files]}
