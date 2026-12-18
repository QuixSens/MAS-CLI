"""Movies & Series through MovieBox-TUI's own engine (the moviebox-bridge process).

`build\\moviebox-bridge\\moviebox-bridge.exe` is MovieBox-TUI's library -
providers, 4KHDHub resolver, DASH sidecar proxy, subtitle download, player
command with its own tracker options - behind JSON lines on stdio
(src\\moviebox-bridge). Nothing of its provider logic is re-implemented here.

`Bridge` supervises that process: started on first use, every call with a
timeout, a crash fails only the calls in flight and the next call starts a
fresh process (within a restart budget), three timeouts in a row restart a
stuck one, and shutdown closes stdin and waits before killing. The bridge exits
by itself when the website's end of the pipe closes, so a crashed website never
leaves it behind. mpv is started detached and keeps playing through all of it.

`VideoService` is what the routes use. The page gets opaque release and subtitle
ids (never URLs); after a bridge restart they are re-resolved by listing the
same episode's releases again and matching the file name. Resume positions come
from the tracker only (`resume_target` of the identity MovieBox itself reports,
`moviebox:<provider>:<subject>[:s<S>e<E>]`); the session is recorded by the mpv
script and the ingester, as for every other player. MovieBox's own Lua tracker
keeps feeding MovieBox's store, so MovieBox-TUI shows the same progress.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import html
import itertools
import json
import logging
import os
import re
import subprocess
import threading
import time
import types
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from watchtracker import player_ctl
from watchtracker.works import dubbed, search_title, work_title

from . import release_probe
from urllib.parse import urlsplit

from .downloads import Downloads
from .images import POSTER, WIDE

log = logging.getLogger("watchweb.moviebox")

# MovieBox-TUI's providers the website offers; the last five are the "hub" sites (its providers/hubsite).
PROVIDERS = ("moviebox", "fourkhdhub", "hdhub4u", "moviesdrive", "movies4u", "dudefilms", "kmmovies", "vegamovies", "rogmovies", "zinkmovies", "cinevood")
PROVIDER_ERROR = "provider must be one of " + ", ".join(PROVIDERS)
PROVIDER_LABEL = {"moviebox": "MovieBox", "fourkhdhub": "4KHDHub", "hdhub4u": "HDHub4u", "moviesdrive": "MoviesDrive",
                  "movies4u": "Movies4u", "dudefilms": "DudeFilms", "kmmovies": "KMMovies",
                  "vegamovies": "VegaMovies", "rogmovies": "RogMovies", "zinkmovies": "ZinkMovies", "cinevood": "CineVood"}
# The sites whose address the bridge takes from the environment (watchtracker.hubdomains settles them).
HUB_ENV = {"fourkhdhub": "MOVIEBOX_FOURKHDHUB_URL", "hdhub4u": "MOVIEBOX_HDHUB4U_URL", "moviesdrive": "MOVIEBOX_MOVIESDRIVE_URL",
           "movies4u": "MOVIEBOX_MOVIES4U_URL", "dudefilms": "MOVIEBOX_DUDEFILMS_URL", "kmmovies": "MOVIEBOX_KMMOVIES_URL",
           "vegamovies": "MOVIEBOX_VEGAMOVIES_URL", "rogmovies": "MOVIEBOX_ROGMOVIES_URL",
           "zinkmovies": "MOVIEBOX_ZINKMOVIES_URL",
           "cinevood": "MOVIEBOX_CINEVOOD_URL"}
RESETTLE_EVERY_S = 600.0
# Search-all: each provider's own answer may take this long (a hub site's first search builds its index).
SEARCH_ALL_S = 30.0
MAX_REMEMBERED = 5000
MAX_ACTIVE = 3
DEDUPE_S = 4.0
HOME_TTL_S = 600.0
# Search-all answers with what is ready after this long; the page asks again for the rest.
SEARCH_FIRST_S = 5.0
SEARCH_CACHE_S = 300.0
SEARCH_FAILED_CACHE_S = 30.0     # a search with a failure in it is worth repeating sooner
SEARCH_RUNS_KEPT = 30
COPY_SEASONS_MAX = 8              # other copies whose seasons a title page merges
COPY_SEASONS_WAIT_S = 12.0
COPY_SEASONS_TTL_S = 600.0
# A provider whose search failed this many times running is left out for a while.
COOL_AFTER_FAILURES = 3
COOL_FOR_S = 300.0
# Fallback when a release will not play: how many files to try, and on which errors.
MAX_RELEASE_ATTEMPTS = 4
MAX_CONTINUE_ATTEMPTS = 7           # Continue / History: nobody is there to pick another one
TRY_NEXT_RELEASE = {"no_stream", "provider", "timeout", "unavailable", "not_seekable"}
# Below this a film simply starts over when its source cannot seek.
NEED_SEEK_S = 60
# A release that would not open is marked down (listed last, skipped by fallbacks) for this long.
DOWN_FOR_S = 1800.0
# Other sources' release lists asked for during a fallback, and how long each may take.
FALLBACK_COPIES = 6
FALLBACK_LIST_S = 25.0
# The phone / TV: the next episode's release is chosen when this much of the current one is left.
PREPARE_NEXT_S = 240.0
# A link that dies again this soon after it was renewed is the file's fault: another release is next.
RELINK_AGAIN_S = 30.0
# How long a fallback waits for the other sources' copies of a title that has not been searched in this run.
FALLBACK_COPIES_S = 12.0
CREATE_NO_WINDOW = 0x08000000
LOG_MAX_BYTES = 5 * 1024 * 1024

# Bridge error kinds -> HTTP status for the page.
STATUS = {"bad_request": 400, "unsupported": 400, "not_found": 404, "unavailable": 503, "timeout": 504,
          "provider": 502, "no_stream": 502, "not_seekable": 502, "player": 500, "io": 500, "bridge_stopped": 503,
          "bridge_unavailable": 503}

# 4KHDHub and HDHub4u ids are site paths ("/dune-movie-195/"): relative, no scheme, host or "..".
_SITE_PATH = re.compile(r"/(?:[A-Za-z0-9_~%-][A-Za-z0-9._~%-]*/){0,5}(?:[A-Za-z0-9_~%-][A-Za-z0-9._~%-]*)?")
_SUBJECT = {"moviebox": re.compile(r"[0-9]{1,30}"), **{p: _SITE_PATH for p in PROVIDERS[1:]}}
_KEY = re.compile(r"^moviebox:([^:]+):(.+?)(?::s(\d+)e(\d+))?$")


class VideoError(Exception):
    def __init__(self, message: str, status: int = 502, code: str = "video_error"):
        super().__init__(message)
        self.status, self.code = status, code


def bridge_error(kind: str, message: str) -> VideoError:
    return VideoError(message or kind, STATUS.get(kind, 502), kind)


def _year(v) -> int | None:
    s = str(v or "")[:4]
    return int(s) if s.isdigit() else None


YEARS_UNKNOWN = 1000                     # search_all: how far a group with no known year is from any year
_LATER_SEASON = re.compile(r"\sS0*(?:[2-9]|[1-9]\d)\s*$", re.IGNORECASE)    # "... S8", not "S1" / "S1-S5"


def _year_distance(group: dict, year: int | None, kind: str) -> int:
    """How far a copy's year is from a search_all group that fits it: for a show, from the year it began."""
    if year is None:
        return 0
    if not group["_years"]:
        return YEARS_UNKNOWN
    if kind == "movie":
        return min(abs(y - year) for y in group["_years"])
    return abs(year - min(group["_years"]))


def _years_fit(group: dict, provider: str, year: int | None, kind: str) -> bool:
    """Films: the same year, one off, or a year missing. Shows: providers disagree (first or last
    air year, one post per season), so a provider's own years must agree - MovieBox lists a 2008
    anthology and the 2016 "Stranger Things" under one name - and no copy predates the show."""
    if year is None:
        return True
    if kind == "movie":
        return not group["_years"] or any(abs(y - year) <= 1 for y in group["_years"])
    own = group["_pyears"].get(provider)
    return (not own or any(abs(y - year) <= 1 for y in own)) and (not group["_years"] or min(group["_years"]) <= year + 1)



def _joined_letters(key: str) -> str:
    """Search results only: "c i d" (from "C.I.D.") and "cid" are one show. Runs of single letters are joined.
    (Stored work keys stay as they are: changing work_title would split existing works.)"""
    out, run = [], []
    for w in key.split():
        if len(w) == 1 and w.isalpha():
            run.append(w)
            continue
        if run:
            out.append("".join(run) if len(run) > 1 else run[0]); run = []
        out.append(w)
    if run:
        out.append("".join(run) if len(run) > 1 else run[0])
    return " ".join(out)

def _dotted(q: str) -> str | None:
    """An abbreviation as titles often spell it: "CID" -> "C.I.D.", "CID 1998" -> "C.I.D. 1998". Only for a
    first word of 2 to 5 capital letters (as typed, or the whole short query), so ordinary words are left alone."""
    words = q.strip().split()
    if not words:
        return None
    w = words[0]
    if not (2 <= len(w) <= 5 and w.isalpha() and (w.isupper() or (len(words) == 1 and len(w) <= 3))):
        return None
    return " ".join([".".join(w.upper()) + "."] + words[1:])

def _text(v):
    """MovieBox text sometimes arrives HTML-escaped ("humanity&apos;s"); the page shows plain text."""
    return html.unescape(v) if isinstance(v, str) else v


def valid_subject(provider: str, subject) -> str:
    if provider not in PROVIDERS:
        raise VideoError(PROVIDER_ERROR, 400, "bad_request")
    if not isinstance(subject, str) or ".." in subject or not _SUBJECT[provider].fullmatch(subject):
        raise VideoError("not a title id from this provider", 400, "bad_request")
    return subject


def identity_key(provider: str, subject: str, season: int, episode: int) -> str:
    """The key the tracker gives what MovieBox reports (identity.resolve_moviebox)."""
    base = f"moviebox:{provider}:{subject}"
    return f"{base}:s{season}e{episode}" if season > 0 or episode > 0 else base


def parse_key(key: str):
    m = _KEY.match(key or "")
    if not m:
        return None
    return m.group(1), m.group(2), int(m.group(3) or 0), int(m.group(4) or 0)


# ---------------------------------------------------------------------------- process supervision

class Bridge:
    """One moviebox-bridge process at a time, restarted on demand."""

    def __init__(self, exe, *, env: dict, cwd: str, log_path, max_starts: int = 5, window_s: float = 120.0,
                 stuck_after: int = 3):
        self.exe, self.env, self.cwd, self.log_path = str(exe), env, cwd, log_path
        self.max_starts, self.window_s, self.stuck_after = max_starts, window_s, stuck_after
        self.generation = 0
        self.started_at = None
        self.last_exit = None              # (generation, exit code, when)
        self.closing = False
        self.on_late = None                # (result) -> None: the answer to a call that had timed out
        self._proc = None
        self._lock = threading.RLock()
        self._write = threading.Lock()
        self._pending: dict[int, concurrent.futures.Future] = {}
        self._ids = itertools.count(1)
        self._starts: deque = deque()
        self._timeouts = 0

    # ------------------------------------------------------------ lifecycle
    @property
    def pid(self):
        p = self._proc
        return p.pid if p is not None and p.poll() is None else None

    def _ensure(self):
        with self._lock:
            if self.closing:
                raise VideoError("the website is shutting down", 503, "bridge_stopped")
            if self._proc is not None and self._proc.poll() is None:
                return self._proc
            now = time.monotonic()
            while self._starts and now - self._starts[0] > self.window_s:
                self._starts.popleft()
            if len(self._starts) >= self.max_starts:
                raise VideoError(f"the MovieBox bridge stopped {len(self._starts)} times in a row; "
                                 f"see logs\\moviebox-bridge.log (it is tried again in a minute or two)",
                                 503, "bridge_unavailable")
            self._rotate_log()
            try:
                proc = subprocess.Popen([self.exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env=self.env, cwd=self.cwd,
                                        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            except OSError as e:
                raise VideoError(f"could not start the MovieBox bridge: {e}", 503, "bridge_unavailable") from None
            self._starts.append(now)
            self.generation += 1
            self.started_at = time.time()
            self._timeouts = 0
            self._proc = proc
            gen = self.generation
            threading.Thread(target=self._read, args=(proc, gen), name=f"moviebox-bridge-out-{gen}",
                             daemon=True).start()
            threading.Thread(target=self._drain_stderr, args=(proc, gen), name=f"moviebox-bridge-err-{gen}",
                             daemon=True).start()
            log.info("MovieBox bridge started (generation %s, pid %s)", gen, proc.pid)
            return proc

    def _rotate_log(self):
        try:
            if self.log_path.exists() and self.log_path.stat().st_size > LOG_MAX_BYTES:
                os.replace(self.log_path, self.log_path.with_suffix(".log.1"))
        except OSError:
            pass

    def _read(self, proc, gen):
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                log.warning("bridge %s: unreadable line %r", gen, raw[:200])
                continue
            fut = self._pending.pop(msg.get("id"), None) if isinstance(msg.get("id"), int) else None
            if fut is None:
                if msg.get("ok") and self.on_late is not None:
                    self.on_late(msg.get("result"))        # it came after its call gave up
                if msg.get("id") is None and not msg.get("ok"):
                    log.warning("bridge %s: %s", gen, msg.get("error"))
                continue
            try:
                if msg.get("ok"):
                    fut.set_result(msg.get("result"))
                else:
                    e = msg.get("error") or {}
                    fut.set_exception(bridge_error(str(e.get("kind") or "provider"), str(e.get("message") or "")))
            except concurrent.futures.InvalidStateError:
                pass                                    # the caller gave up (timeout) a moment ago
        code = proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        self.last_exit = (gen, code, time.time())
        with self._lock:
            if self._proc is proc:
                self._proc = None
            stale = [i for i, f in list(self._pending.items()) if getattr(f, "_bridge_gen", None) == gen]
        if not self.closing:
            log.warning("MovieBox bridge generation %s exited with code %s", gen, code)
        for i in stale:
            fut = self._pending.pop(i, None)
            try:
                if fut is not None and not fut.done():
                    fut.set_exception(VideoError(
                        "the website is shutting down" if self.closing else
                        f"the MovieBox bridge stopped (exit {code}); it starts again with the next request - try again",
                        503, "bridge_stopped"))
            except concurrent.futures.InvalidStateError:
                pass

    def _drain_stderr(self, proc, gen):
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "ab") as fh:
                fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} bridge generation {gen} pid {proc.pid}\n".encode())
                fh.flush()
                for line in proc.stderr:
                    fh.write(line)
                    fh.flush()
        except (OSError, ValueError):
            pass

    def kill(self, reason: str):
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            log.warning("killing the MovieBox bridge (pid %s): %s", proc.pid, reason)
            proc.kill()

    def close(self, timeout: float = 5.0):
        """Ask the bridge to stop, close its stdin, wait, then kill."""
        with self._lock:
            self.closing = True
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            with self._write:
                proc.stdin.write(b'{"id": 0, "op": "shutdown"}\n')
                proc.stdin.flush()
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)

    # ------------------------------------------------------------ calls
    def submit(self, op: str, **args) -> concurrent.futures.Future:
        with self._lock:
            proc = self._ensure()
            gen = self.generation
        rid = next(self._ids)
        fut: concurrent.futures.Future = concurrent.futures.Future()
        fut._bridge_gen, fut._bridge_id = gen, rid
        self._pending[rid] = fut
        line = (json.dumps({"id": rid, "op": op, **args}) + "\n").encode()
        try:
            with self._write:
                proc.stdin.write(line)
                proc.stdin.flush()
        except (OSError, ValueError):
            self._pending.pop(rid, None)
            raise VideoError("the MovieBox bridge stopped; try again", 503, "bridge_stopped") from None
        return fut

    def _timed_out(self, fut, op, timeout):
        self._pending.pop(getattr(fut, "_bridge_id", None), None)
        self._timeouts += 1
        if self._timeouts >= self.stuck_after:
            self.kill(f"{self._timeouts} requests in a row timed out")
        return VideoError(f"MovieBox did not answer in {timeout:g} s ({op})", 504, "timeout")

    def call(self, op: str, timeout: float = 45.0, **args):
        fut = self.submit(op, **args)
        try:
            result = fut.result(timeout)
        except concurrent.futures.TimeoutError:
            raise self._timed_out(fut, op, timeout) from None
        self._timeouts = 0
        return result

    async def acall(self, op: str, timeout: float = 45.0, **args):
        fut = await asyncio.to_thread(self.submit, op, **args)
        try:
            result = await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except asyncio.TimeoutError:
            raise self._timed_out(fut, op, timeout) from None
        self._timeouts = 0
        return result

    def status(self) -> dict:
        return {"running": self.pid is not None, "pid": self.pid, "generation": self.generation,
                "starts_in_window": len(self._starts),
                "last_exit": None if self.last_exit is None else
                {"generation": self.last_exit[0], "code": self.last_exit[1], "at": int(self.last_exit[2] * 1000)}}


# ---------------------------------------------------------------------------- service

@dataclass
class _Release:
    provider: str
    subject: str
    season: int
    episode: int
    filename: str
    quality: str | None
    gen: int
    bridge_id: str
    info: dict = field(default_factory=dict)      # what choices.record keeps of it


@dataclass
class _Caption:
    release: str
    name: str
    gen: int
    bridge_id: str


# A theatre recording: camera / telesync / telecine copies, whatever the resolution label says.
_THEATRE = re.compile(r"(?<![a-z])(?:hd-?)?(?:cam(?:rip)?|ts|tc|telesync|telecine|predvd|pre-dvd)(?![a-z])|hq[ ._-]?hdtc"
                      r"|(?<![a-z])hdtc(?![a-z])|(?<![a-z])hdts(?![a-z])", re.IGNORECASE)
# How a file was made, best first; the first pattern found names it.
_TIERS = (("REMUX", 6, re.compile(r"remux", re.I)),
          ("BluRay", 5, re.compile(r"blu-?ray|bdrip|brrip|(?<![a-z])bd(?:25|50)?(?![a-z])", re.I)),
          ("WEB-DL", 4, re.compile(r"web-?dl|(?<![a-z])web(?![a-z-]?rip)|amzn|(?<![a-z])nf(?![a-z])|dsnp|hmax|jiohotstar|hotstar|zee5|sonyliv", re.I)),
          ("WEBRip", 3, re.compile(r"web-?rip", re.I)),
          ("HDTV", 2, re.compile(r"hdtv|hdrip|dvdrip|(?<![a-z])dvd(?![a-z])|vod-?rip", re.I)))


# Where the title ends in a file name: an episode / season mark, a year, a resolution or a release tag.
_NAME_END = re.compile(r"(?<![a-z0-9])(?:s\d{1,2}(?:e\d{1,3})?|e\d{1,3}|season|episode|ep|(?:19|20)\d\d|\d{3,4}p|4k|uhd"
                       r"|hevc|x26[45]|h\.?26[45]|web|bluray|hindi|english|dual|multi|hdtc|hdts|cam)(?![a-z0-9])",
                       re.IGNORECASE)


def names_other_title(filename: str | None, title: str | None) -> str | None:
    """The title a release's file names when it shares no word with the title it is listed under (MovieBox's
    "The Night Manager" 2023 id serves "Zakhm" files): None when they agree or either says too little."""
    name = re.sub(r"[._\[\]()]+", " ", filename or "")
    m = _NAME_END.search(name)
    head = (name[:m.start()] if m else name).strip(" -–")
    if not title or len(head) < 3:
        return None
    a, b = set(work_title(head).split()), set(work_title(title).split())
    if not a or not b or a & b:
        return None
    return head


PHONE_MAX_BYTES = 3_500_000_000       # about 3 Mbit/s for a 2.5 h film

# The TV streams over the household's line, not a PC's wired one: a 70 GB 4K remux (56 Mbit/s) stalled after 11 s on a
# 12 Mbit/s line (2026-12-18). The player measures what the line carries while a video loads (LineMeter.kt, "net_bps"
# in its ticks); versions are then chosen to fit a 2.5 h film into three quarters of that. Kept in data\web\line.json
# so the first film after a restart knows it too.
TV_LINE_DEFAULT_BPS = 12_000_000
_line: dict = {"bps": None, "path": None, "saved": 0.0, "saved_bps": None}


def set_line_store(path: Path) -> None:
    """Where the measured line speed is kept (WebApp, at start)."""
    _line["path"] = path
    try:
        v = json.loads(path.read_text(encoding="utf-8")).get("bps")
        if isinstance(v, (int, float)) and v > 0:
            _line["bps"] = _line["saved_bps"] = float(v)
    except (OSError, ValueError, AttributeError):
        pass


def note_line_speed(bps: float) -> None:
    """The player's latest measurement (bits per second); saved when it moved by a fifth, at most once a minute."""
    if not (isinstance(bps, (int, float)) and 100_000 <= bps <= 10_000_000_000):
        return
    _line["bps"] = float(bps)
    old, now, path = _line["saved_bps"], time.time(), _line["path"]
    if path is None or now - _line["saved"] < 60 or (old and abs(bps - old) < old / 5):
        return
    _line["saved"], _line["saved_bps"] = now, float(bps)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"bps": int(bps)}), encoding="utf-8")
    except OSError:
        log.debug("line speed not saved", exc_info=True)


def tv_max_bytes() -> int:
    """The largest file the TV's line streams without stalling: a 2.5 h film at three quarters of the line."""
    return int((_line["bps"] or TV_LINE_DEFAULT_BPS) * 0.75 / 8 * 9000)


def grade_release(provider: str, filename: str | None, resolution: int | None, size_bytes: int | None,
                  title: str | None = None) -> dict:
    """What a release is worth to the viewer: how it was made (`tier`), whether it is a theatre recording,
    and `rank` (higher is better) to order every source's releases of one episode together.

    Resolution counts up to 1080p (a 4K remux is not the safe default to stream); then the tier; then the
    size, the bitrate stand-in (same episode, same resolution: bigger is better). MovieBox's own streams
    are re-encoded small: they rank as a WEB copy of unknown size whatever their label says."""
    name = (filename or "").replace("_", " ")
    theatre = bool(_THEATRE.search(name.replace("camera", "").replace("Camera", "")))
    label, tier = None, 3
    for tl, rank, rx in _TIERS:
        if rx.search(name):
            label, tier = tl, rank
            break
    if theatre:
        label, tier = "Theatre recording", 0
    other = names_other_title(filename, title)
    size = size_bytes if (size_bytes or 0) >= 50e6 else 0
    if provider == "moviebox":
        tier, size = min(tier, 2), 0
    res = resolution or 0
    ok = 0 if theatre or other else 1
    platform = os.environ.get("WATCHWEB_PLATFORM")
    if platform == "android-tv":
        # What the line carries first (tv_max_bytes); within it as on a computer: up to 1080p, how it was made, 4K,
        # the bigger. Nothing fits: the smallest.
        fits = size <= tv_max_bytes()
        rank = [ok, 1 if fits else 0, min(res, 1080) if fits else 0, tier if fits else 0,
                1 if fits and res > 1080 else 0, int(size // 1_000_000) * (1 if fits else -1)]
    elif platform == "android-phone":
        # A small screen, often on mobile data: 1080p before 4K, and a file over PHONE_MAX_BYTES only when
        # nothing smaller has that resolution (then the smallest of them).
        fits = res <= 1080 and size <= PHONE_MAX_BYTES
        rank = [ok, min(res, 1080), 1 if res <= 1080 else 0, 1 if fits else 0, tier if fits else 0,
                int(size // 1_000_000) * (1 if fits else -1)]
    else:
        rank = [ok, min(res, 1080), tier, 1 if res > 1080 else 0, int(size // 1_000_000)]
    return {"tier": label, "theatre": theatre, "other_title": other, "rank": rank}


_HDR = re.compile(r"(?<![a-z0-9])(?:hdr(?:10)?\+?|dv|dolby ?vision|dovi)(?![a-z])", re.IGNORECASE)
_RES = re.compile(r"(?<!\d)(2160|1440|1080|720|576|480|360)p(?![a-z0-9])|(?<![a-z0-9])(4k|uhd)(?![a-z0-9])", re.IGNORECASE)


def resolution_of(filename: str | None) -> int | None:
    """The resolution a file name states."""
    m = _RES.search(filename or "")
    return None if m is None else int(m.group(1)) if m.group(1) else 2160


def _bucket(res: int | None) -> int:
    """Resolutions a viewer would call the same (1072p and 1080p, 2160p and 2026p)."""
    r = res or 0
    return 0 if r <= 0 else next((b for b in (360, 480, 576, 720, 1080, 1440) if r <= b * 1.12), 2160)


def similarity(wanted: dict, r: dict, provider: str) -> int:
    """How much a release is like the one the viewer plays (`wanted`: a release_choice). 0: another resolution.
    The very file scores highest; then the same making, HDR, codec, language, source, and a similar size."""
    if r.get("filename") and r["filename"] == wanted.get("filename") and (provider == wanted.get("provider")):
        return 1000
    want_res = _bucket(wanted.get("resolution") or resolution_of(wanted.get("filename")))
    if not want_res or _bucket(r.get("resolution") or resolution_of(r.get("filename"))) != want_res:
        return 0

    def same(field):
        a, b = wanted.get(field), r.get(field)
        return bool(a) and bool(b) and str(a).lower() == str(b).lower()
    score = 10
    score += 40 if same("tier") else 0
    score += 30 if bool(_HDR.search(wanted.get("filename") or "")) == bool(_HDR.search(r.get("filename") or "")) else 0
    score += 20 if provider == wanted.get("provider") else 0
    score += 15 if same("language") else 0
    score += 10 if same("codec") else 0
    a, b = wanted.get("size_bytes") or 0, r.get("size_bytes") or 0
    if a >= 50e6 and b >= 50e6:
        score += round(25 * min(a, b) / max(a, b))
    return score


def playable(r: dict) -> bool:
    """Fit to be picked for the viewer: opened lately, not a theatre recording, not another title's file."""
    return not r.get("down") and not r.get("theatre") and not r.get("other_title")


def closest_release(candidates: list[tuple[str, dict]], wanted: dict) -> tuple[str, dict] | None:
    """The (provider, release) most like `wanted`, of its resolution; None when there is none."""
    scored = [(similarity(wanted, r, p), r.get("rank") or [], p, r) for p, r in candidates if playable(r) or
              (r.get("filename") == wanted.get("filename") and not r.get("down"))]
    scored = [s for s in scored if s[0] > 0]
    if not scored:
        return None
    _, _, p, r = max(scored, key=lambda s: (s[0], s[1]))
    return p, r


def choose_release(releases: list[dict], preferred_filename: str | None = None) -> dict | None:
    """For Play from the library: the file MovieBox last played for this episode (unless it is down),
    else the best graded release (theatre copies and releases that just failed last), else the first."""
    if not releases:
        return None
    if preferred_filename:
        for r in releases:
            if r.get("filename") == preferred_filename and not r.get("down"):
                return r

    def rank(r):
        g = r.get("rank") or grade_release("", r.get("filename"), r.get("resolution"), r.get("size_bytes"))["rank"]
        return (not r.get("down"), g)
    return max(releases, key=rank)


def _timing(provider: str, op: str, started: float, result: str, detail: str = "") -> None:
    """One parseable line per provider call: scripts\\provider_timings.py reads them (`detail` goes last)."""
    log.info("timing provider=%s op=%s ms=%d result=%s%s", provider, op,
             round((time.monotonic() - started) * 1000), result, f" {detail}" if detail else "")


class Cooldowns:
    """Stops asking a provider that keeps failing, then tries it again after a while.
    Only failures count: a search with no hits is an answer."""

    def __init__(self, after: int = COOL_AFTER_FAILURES, seconds: float = COOL_FOR_S, clock=time.monotonic):
        self.after, self.seconds, self.clock = after, seconds, clock
        self._failures: dict[str, int] = {}
        self._until: dict[str, float] = {}

    def remaining(self, provider: str) -> float:
        return max(0.0, self._until.get(provider, 0.0) - self.clock())

    def record(self, provider: str, ok: bool) -> None:
        if ok:
            self._failures.pop(provider, None)
            self._until.pop(provider, None)
            return
        self._failures[provider] = self._failures.get(provider, 0) + 1
        if self._failures[provider] >= self.after:
            self._until[provider] = self.clock() + self.seconds
            log.info("provider %s failed %d searches in a row; skipped for %.0f s", provider,
                     self._failures[provider], self.seconds)


class _SearchRun:
    """One query across the providers. Lives on after its first answer, so that the page can
    ask again for what was still pending, and a repeat of the query needs no new requests."""

    def __init__(self, query: str):
        self.query = query
        self.started = time.monotonic()
        self.answers: dict[str, tuple] = {}     # provider -> (items, error or None)
        self.tasks: list[asyncio.Task] = []

    @property
    def done(self) -> bool:
        return all(t.done() for t in self.tasks)

    def fresh(self) -> bool:
        failed = any(err is not None for _, err in self.answers.values())
        return not self.done or time.monotonic() - self.started < (SEARCH_FAILED_CACHE_S if failed else SEARCH_CACHE_S)


def _drive_page(url) -> str | None:
    """A file page that can copy the file into the viewer's Google Drive (GDFlix), shown as a link the
    browser opens. Only an https GDFlix page, or a link that redirects to one (fastdlserver, gdlink, only-apis), passes."""
    if not isinstance(url, str):
        return None
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    ok = parts.scheme == "https" and any(g in host for g in ("gdflix.", "fastdlserver.", "gdlink.", "only-apis."))
    return url if ok else None


class VideoService:
    # Class default as well as the __init__ argument: code (and test doubles) that builds the service without
    # __init__ keeps the desktop behaviour (mpv started by the bridge).
    player_host = None
    # What the viewer plays (watchtracker.choices; set by the app): (key, meta) -> [choice], and recording one.
    choices_for = record_choice = None
    # identity key -> [(provider, subject)]: the same title on other sources, from the library (set by the app).
    same_titles = None
    # (playback session id) -> True / False / None (not closed yet): whether it reached the end of its file (set by the app).
    session_eof = None
    # Hub-site addresses checked again after a failure (see _hub_trouble); class defaults for services built without __init__.
    _resettled_at = -RESETTLE_EVERY_S
    _restart_pending = False
    _bridge = None

    def __init__(self, paths, cfg, jobs, images, *, tracker_states, resume_for, bridge_env: dict | None = None,
                 exe=None, artwork=None, player_host=None):
        self.player_host = player_host          # the TV's native player (tvplayer); None: mpv started by the bridge
        self._tv_tasks: set = set()
        self.paths, self.cfg, self.jobs, self.images = paths, cfg, jobs, images
        self.artwork = artwork                  # show -> poster index (library rows carry no artwork)
        self.tracker_states = tracker_states    # (provider, subject, meta) -> {key: state}  (sync)
        self.resume_for = resume_for            # (identity key, meta) -> start (s) | None   (sync)
        # WATCHWEB_BRIDGE_EXE (absolute path wins over root): Android's libmoviebox_bridge.so
        self.exe = exe or paths.root / os.environ.get("WATCHWEB_BRIDGE_EXE", "build/moviebox-bridge/moviebox-bridge.exe")
        self.available = self.exe.exists()
        self.reason = None if self.available else \
            "the MovieBox bridge is not built (build\\moviebox-bridge); run .\\scripts\\Build-MovieBoxBridge.ps1"
        self.bridge_env = dict(bridge_env or {})   # tests only (set in Python, never from a request)
        self._bridge: Bridge | None = None
        self._rel: dict[str, _Release] = {}
        self._cap: dict[str, _Caption] = {}
        self._titles: dict[tuple, str] = {}       # (provider, subject) -> title, for job labels
        # (provider, subject) -> {"title", "year", "series"}: finds other sources' copies of a title never played here
        self._meta: dict[tuple, dict] = {}
        self._home: dict[int, tuple[float, dict]] = {}   # page -> (when, catalog page)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._groups: dict[tuple, list] = {}       # (provider, subject) -> the copies of its search-all group
        self._group_query: dict[tuple, str] = {}   # (provider, subject) -> the search-all query that grouped it
        self._season_cache: dict[tuple, tuple] = {}  # (provider, subject) -> (monotonic, details seasons)
        self._searches: dict[str, _SearchRun] = {}
        self._single_searches: dict[tuple, tuple[float, list]] = {}
        self.cooldowns = Cooldowns()
        self.on_phone = player_host is not None and os.environ.get("WATCHWEB_PLATFORM") == "android-phone"
        self.downloads = Downloads(paths.downloads, offline=self.on_phone,
                                   on_active=self._downloads_active if self.on_phone else None)
        self._down: dict[tuple, float] = {}       # (provider, filename) -> when it last would not open
        self._resettled_at = -RESETTLE_EVERY_S     # monotonic: when the hub sites' addresses were last checked again
        self._restart_pending = False              # new addresses wait for the bridge to be idle

    # ------------------------------------------------------------ hub-site addresses
    def _hub_trouble(self, provider: str, code: str | None) -> None:
        """A hub site failed: its address may have moved since the bridge started (2026-12-08: MoviesDrive's
        listed new5 redirected to itself, the site was on new6). Check every address again in the background
        (at most every 10 minutes); one that changed reaches the bridge at its next start, see _apply_addresses."""
        if provider not in HUB_ENV or code in ("not_found", "no_match", "bad_request", "cooling")                 or getattr(self, "bridge_env", None) or not isinstance(self._bridge, Bridge):
            return
        now = time.monotonic()
        if now - self._resettled_at < RESETTLE_EVERY_S:
            return
        self._resettled_at = now
        threading.Thread(target=self._resettle, args=(provider, code), daemon=True, name="hub-addresses").start()

    def _check_addresses_if_due(self, provider: str) -> None:
        """The 12-hourly check while the website keeps running: it was made only when the bridge started, so a site
        left open for days kept an address until something failed."""
        if provider not in HUB_ENV or getattr(self, "bridge_env", None) or not isinstance(self._bridge, Bridge) \
                or time.monotonic() - self._resettled_at < RESETTLE_EVERY_S:
            return
        from watchtracker.adapters import moviebox as mb
        if mb.hub_domains_due(self.paths):
            self._hub_trouble(provider, "due")

    def _resettle(self, provider: str, code: str | None) -> None:
        from watchtracker.adapters import moviebox as mb
        try:
            mb.refresh_hub_domains(self.paths, force=True)
        except Exception:  # noqa: BLE001 - the old addresses stay
            log.exception("checking the hub sites' addresses failed")
            return
        b = self._bridge
        if b is None:
            return
        changed = {var: url for var, url in mb.hub_urls(self.paths).items()
                   if var not in os.environ and b.env.get(var) != url}
        if not changed:
            log.info("%s (%s): the hub sites' addresses were checked and are unchanged", provider, code)
            return
        log.info("%s (%s): hub sites moved: %s", provider, code,
                 ", ".join(f"{v.removeprefix('MOVIEBOX_').removesuffix('_URL')} -> {u}" for v, u in changed.items()))
        b.env.update(changed)
        from watchtracker import hubdomains
        if code in ("due", "incomplete") and not any(v in hubdomains.SITES for v in changed):
            return                 # only a file host's address, and nothing failed: the next start of the bridge takes it
        self._restart_pending = True
        self._apply_addresses()

    def _apply_addresses(self) -> None:
        """Restart the bridge with the new addresses once nothing of it is starting or playing (its DASH proxies
        belong to the playing film). Asked again by every later request until then."""
        if not self._restart_pending or self._bridge is None:
            return
        if any(j.kind == "video" for j in self.jobs.active()):
            return
        self._restart_pending = False
        self._bridge.kill("hub-site addresses changed")

    @property
    def bridge(self) -> Bridge:
        if not self.available:
            raise VideoError(self.reason, 503, "video_unavailable")
        if self._restart_pending:
            self._apply_addresses()
        with self._lock:
            if self._bridge is None:
                from watchtracker.adapters import moviebox as mb
                mb.seed_config(self.paths)
                # The app starts with the last good addresses and checks them once it is in use
                # (_check_addresses_if_due): checking ten sites first held up every page for seconds.
                if not self.bridge_env and self.player_host is None:          # tests set bridge_env and must not reach the network
                    mb.refresh_hub_domains(self.paths)
                env = mb.child_env(self.paths)
                env.pop("MOVIEBOX_BRIDGE_TEST_OPS", None)
                env["WATCHTRACKER_OWNER"] = "web"        # inherited by the mpv it starts: see app.OWNER
                env.update(self.bridge_env)
                self._bridge = Bridge(self.exe, env=env, cwd=str(self.paths.root),
                                      log_path=self.paths.logs / "moviebox-bridge.log")
                self._bridge.on_late = self._end_unwanted
            return self._bridge

    def status(self) -> dict:
        b = self._bridge
        return {"available": self.available, "reason": self.reason, "providers": list(PROVIDERS),
                "bridge": b.status() if b else {"running": False}}

    async def aclose(self):
        for run in self._searches.values():
            for t in run.tasks:
                t.cancel()
        if self._bridge is not None:
            await asyncio.to_thread(self._bridge.close)

    def _token(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    # ------------------------------------------------------------ shaping
    def _remember_poster(self, provider, subject, url):
        if self.artwork is not None and provider and subject:
            self.artwork.remember(f"moviebox:{provider}:{subject}", url)

    def _groups_poster(self, provider, subject) -> str | None:
        """The poster shown for a title (its own, else one of its other copies')."""
        keys = [(provider, subject)] + [(c["provider"], c["subject"]) for c in self._groups.get((provider, subject)) or []]
        for p, s in keys if self.artwork is not None else ():
            hit = self.artwork.lookup(f"moviebox:{p}:{s}")
            if hit and hit.get("poster"):
                return hit["poster"]
        return None

    def catalog_item(self, it: dict, metrics: dict | None = None) -> dict:
        ident = it.get("id") or {}
        self._remember_poster(ident.get("provider"), ident.get("value"), it.get("poster_url"))
        out = {"provider": ident.get("provider"), "subject": ident.get("value"), "title": _text(it.get("title")),
               "type": it.get("media_type"), "year": it.get("year"), "seasons": it.get("season_count"),
               "poster": self.images.register(it.get("poster_url"), POSTER)}
        if metrics:
            m = metrics.get(str(ident.get("value")))
            if m:
                out["metrics"] = m
        return out

    # ------------------------------------------------------------ discovery
    async def home(self, page: int = 1) -> dict:
        # The website's Home shows page 1 on every visit: MovieBox is asked again after HOME_TTL_S.
        hit = self._home.get(page)
        if hit is not None and time.monotonic() - hit[0] < HOME_TTL_S:
            return hit[1]
        res = await self.bridge.acall("homepage", tab="2", page=page)
        metrics = res.get("metrics") or {}
        out = {"page": page, "items": [self.catalog_item(i, metrics) for i in res.get("items") or []]}
        self._home[page] = (time.monotonic(), out)
        return out

    async def search(self, provider: str, q: str, page: int = 1) -> list[dict]:
        if provider not in PROVIDERS:
            raise VideoError(PROVIDER_ERROR, 400, "bad_request")
        key = (provider, q.casefold(), page)
        hit = self._single_searches.get(key)
        if hit is not None and time.monotonic() - hit[0] < SEARCH_CACHE_S:
            return hit[1]
        started = time.monotonic()
        try:
            items = await self.bridge.acall("search", provider=provider, q=q, page=page)
        except VideoError as e:
            _timing(provider, "search", started, e.code)
            self._hub_trouble(provider, e.code)
            raise
        _timing(provider, "search", started, "ok" if items else "no_match")
        out = [self.catalog_item(i) for i in items or []]
        if len(self._single_searches) >= SEARCH_RUNS_KEPT:
            self._single_searches.pop(next(iter(self._single_searches)))
        self._single_searches[key] = (time.monotonic(), out)
        return out

    async def _search_one(self, run: _SearchRun, p: str) -> None:
        wait = self.cooldowns.remaining(p)
        if wait > 0:
            run.answers[p] = ([], {"code": "cooling", "message": f"failing repeatedly, tried again in {wait / 60:.0f} min"})
            return
        started = time.monotonic()
        try:
            items = await self.bridge.acall("search", timeout=SEARCH_ALL_S, provider=p, q=run.query, page=1) or []
            dotted = _dotted(run.query)
            if dotted:                        # "CID" is listed as "C.I.D.": the sites' own search does not see that
                try:
                    more = await self.bridge.acall("search", timeout=SEARCH_ALL_S, provider=p, q=dotted, page=1) or []
                except VideoError:
                    more = []
                seen = {self.catalog_item(x).get("subject") for x in items if x}
                extra = [x for x in more if x and self.catalog_item(x).get("subject") not in seen]
                # typed in capitals ("CID"): the dotted spelling is what was meant, its hits lead; else they follow
                items = extra + items if run.query.split()[0].isupper() else items + extra
        except VideoError as e:
            _timing(p, "search", started, e.code)
            self._hub_trouble(p, e.code)
            self.cooldowns.record(p, False)
            run.answers[p] = ([], {"code": e.code, "message": str(e)})
            return
        _timing(p, "search", started, "ok" if items else "no_match")
        self.cooldowns.record(p, True)
        run.answers[p] = (items, None)

    def _search_run(self, q: str) -> _SearchRun:
        key = q.casefold()
        run = self._searches.get(key)
        if run is not None and run.fresh():
            return run
        run = _SearchRun(q)
        loop = asyncio.get_running_loop()
        run.tasks = [loop.create_task(self._search_one(run, p)) for p in PROVIDERS]
        self._searches.pop(key, None)
        self._searches[key] = run
        while len(self._searches) > SEARCH_RUNS_KEPT:
            self._searches.pop(next(iter(self._searches)))
        return run

    async def search_all(self, q: str) -> dict:
        """Every provider at once, its hits grouped by title: one entry per film or show, listing each
        copy (provider + subject). A provider that fails or times out only misses from the result.

        A slow provider must not hold up the others: this answers with what is ready after
        SEARCH_FIRST_S, naming the rest in `pending`. Asking again returns what has arrived since."""
        run = self._search_run(q)
        pending = [t for t in run.tasks if not t.done()]
        wait = SEARCH_FIRST_S - (time.monotonic() - run.started)
        if pending and wait > 0:
            await asyncio.wait(pending, timeout=wait)
        answers = [(p, *run.answers[p]) for p in PROVIDERS if p in run.answers]
        waiting = [p for p in PROVIDERS if p not in run.answers]
        groups: list[dict] = []
        for p, items, _ in answers:
            # Originals first, so that a dub (title only, for shows) joins its original rather than founding the entry.
            for rank, it in sorted(enumerate(items), key=lambda x: dubbed(_text((x[1] or {}).get("title")))):
                v = self.catalog_item(it)
                if not v.get("subject") or not v.get("title"):
                    continue
                kind = "series" if v.get("type") == "series" else "movie"
                key, year = _joined_letters(work_title(v["title"])), _year(v.get("year"))
                if not key:
                    continue
                # A dub's listing has a year of its own (when the dub came out): for shows only its title counts.
                own_year = None if kind == "series" and dubbed(v["title"]) else year
                # When the show began: a listing of a later season only ("Game of Thrones S8") does not say.
                began = None if kind == "series" and _LATER_SEASON.search(v["title"]) else own_year

                def note(g):
                    if began:
                        g["_years"].add(began)
                    if own_year:
                        g["_pyears"].setdefault(p, set()).add(own_year)
                # MovieBox lists a show once per season (that season's year), under one id.
                g = next((g for g in groups for c in g["copies"] if c["provider"] == p and c["subject"] == v["subject"]), None)
                if g is not None:
                    note(g)
                    continue
                # Two works of one name: the copy joins the one nearest its year (a yearless copy, the first).
                g = min((g for g in groups if g["_key"] == key and g["type"] == kind and _years_fit(g, p, own_year, kind)),
                        key=lambda g: _year_distance(g, year, kind), default=None)
                if g is None:
                    g = {"_key": key, "_years": set(), "_pyears": {}, "_rank": rank, "type": kind, "copies": []}
                    groups.append(g)
                g["_rank"] = min(g["_rank"], rank)
                note(g)
                g["copies"].append({"provider": p, "subject": v["subject"], "title": v["title"], "year": v.get("year"),
                                    "seasons": v.get("seasons"), "poster": v.get("poster")})
        wanted = _joined_letters(work_title(q))
        ranked = []
        for g in groups:
            # The richest metadata leads: MovieBox, then 4KHDHub, then the hub sites; a dub's own listing last.
            copies = sorted(g["copies"], key=lambda c: (PROVIDERS.index(c["provider"]), dubbed(c["title"])))
            lead = copies[0]
            item = {"provider": lead["provider"], "subject": lead["subject"], "title": lead["title"], "type": g["type"],
                    "year": lead["year"] or (str(min(g["_years"])) if g["_years"] else None),
                    "seasons": max((c["seasons"] or 0 for c in copies), default=0) or None,
                    "poster": next((c["poster"] for c in copies if c["poster"]), None),
                    "copies": [{k: c[k] for k in ("provider", "subject", "title", "year")} for c in copies],
                    "sources": sorted({c["provider"] for c in copies}, key=PROVIDERS.index)}
            ranked.append(((g["_key"] != wanted, -len(item["sources"]), g["_rank"]), item))
            self._remember_group(item, q)
        ranked.sort(key=lambda x: x[0])
        return {"items": [item for _, item in ranked], "pending": waiting,
                "sources": {p: ("ok" if err is None else err) for p, _, err in answers}}

    def _remember_group(self, item: dict, query: str):
        """Each copy's group (for its title page) and what it is (title, year, kind), so that a copy
        never played here still resumes where another source's copy of it left off."""
        if len(self._groups) > MAX_REMEMBERED:
            self._groups.clear()
            self._group_query.clear()
        series = item["type"] == "series"
        mine = {(c["provider"], c["subject"]) for c in item["copies"]}
        for c in item["copies"]:
            k = (c["provider"], c["subject"])
            # A narrower search ("Dhindhora Season 2" finds MovieBox's listings only) must not shrink the
            # group a title page and the playback fallback already know: a group holding all of these stays.
            known = self._groups.get(k)
            if known is not None and known is not item["copies"] and \
                    mine < {(x["provider"], x["subject"]) for x in known}:
                continue
            self._groups[k] = item["copies"]
            self._group_query[k] = query
            self._meta.setdefault(k, {"title": _text(c["title"]), "year": _year(c["year"]) or _year(item["year"]),
                                      "series": series})
            self._titles.setdefault(k, _text(c["title"]) or "")

    async def copies(self, provider: str, subject: str) -> dict:
        """The other sources' copies of a title, as the search-all that grouped it sees them now; for a
        title not seen in one (opened from History or Home), a search-all for its plain title finds them.

        That search may still be waiting on slow providers: they are named in `pending`, and asking again
        returns the group with what has arrived since (the run is cached, so this re-asks no provider)."""
        valid_subject(provider, subject)
        k = (provider, subject)
        query = self._group_query.get(k)
        if query is None:
            if k not in self._meta:
                await self.title(provider, subject)
            # "The Night Manager [Hindi]" as typed finds the show on MovieBox only: search its plain title.
            query = search_title((self._meta.get(k) or {}).get("title"))
        pending = (await self.search_all(query))["pending"] if query else []
        found = self._groups.get(k)
        if not found:
            found = [{"provider": provider, "subject": subject, "title": self._titles.get(k), "year": None}]
        return {"items": found, "pending": pending}

    async def copy_seasons(self, provider: str, subject: str) -> dict:
        """Every season and episode the other copies of a show list (as `copies` last grouped them), merged
        by number. 2026-12-03: MovieBox had Panchayat Seasons 1-4 and HDHub4u Season 5 too; the title page
        showed MovieBox's seasons only, so Season 5 could not be picked."""
        valid_subject(provider, subject)
        k = (provider, subject)
        copies = self._groups.get(k) or []
        others = [c for c in copies if (c["provider"], c["subject"]) != k][:COPY_SEASONS_MAX]

        async def one(c):
            ck = (c["provider"], c["subject"])
            hit = self._season_cache.get(ck)
            if hit is not None and time.monotonic() - hit[0] < COPY_SEASONS_TTL_S:
                return hit[1]
            try:
                d = await asyncio.wait_for(self.bridge.acall("details", provider=c["provider"], subject=c["subject"]),
                                           COPY_SEASONS_WAIT_S)
            except Exception as e:  # one source failing must not hide the others' seasons
                log.info("copy seasons %s %s: %s", c["provider"], c["subject"], e)
                if isinstance(e, VideoError):
                    self._hub_trouble(c["provider"], e.code)
                return {}
            self._season_cache[ck] = (time.monotonic(), d)
            return d

        details = await asyncio.gather(*(one(c) for c in others))
        merged: dict[int, dict[int, dict]] = {}
        for d in details:
            for s in d.get("seasons") or []:
                n = s.get("number")
                if not isinstance(n, int):
                    continue
                eps = merged.setdefault(n, {})
                for e in s.get("episodes") or []:
                    if isinstance(e.get("number"), int):
                        eps.setdefault(e["number"], {"number": e["number"], "title": e.get("title"),
                                                     "overview": e.get("overview")})
        # What the other copies say about the title, the richest source first (copies are in PROVIDERS order,
        # MovieBox leading): a hub site's post often has no poster or synopsis (MoviesDrive's Panchayat), and the
        # title page fills only what its own copy lacks.
        info: dict = {}
        for d in details:
            for field_, value in (("description", _text(d.get("description"))), ("tagline", _text(d.get("tagline"))),
                                  ("imdb_rating", d.get("imdb_rating")), ("director", d.get("director")),
                                  ("stars", d.get("stars")), ("duration", d.get("duration")),
                                  ("genres", d.get("genres") or None), ("year", d.get("year")),
                                  ("poster", d.get("poster_url"))):
                if value and field_ not in info:
                    info[field_] = value
        if info.get("poster"):
            self._remember_poster(provider, subject, info["poster"])
            info["poster"] = self.images.register(info["poster"], WIDE)
        return {"seasons": [{"number": n, "episodes": [eps[e] for e in sorted(eps)]} for n, eps in sorted(merged.items())],
                "info": info}

    async def title(self, provider: str, subject: str) -> dict:
        valid_subject(provider, subject)
        try:
            d = await self.bridge.acall("details", provider=provider, subject=subject)
        except VideoError as e:
            self._hub_trouble(provider, e.code)
            raise
        self._remember_poster(provider, subject, d.get("poster_url"))
        dubs = [{"subject": x.get("subject_id"), "label": x.get("label"), "language": x.get("language"),
                 "current": x.get("subject_id") == subject} for x in d.get("dubs") or []]
        out = {
            "provider": provider, "subject": subject, "title": _text(d.get("title")), "type": d.get("media_type"),
            "year": d.get("year"), "description": _text(d.get("description")), "tagline": _text(d.get("tagline")),
            "imdb_rating": d.get("imdb_rating"), "director": d.get("director"), "stars": d.get("stars"),
            "duration": d.get("duration"), "genres": d.get("genres") or [],
            "poster": self.images.register(d.get("poster_url"), WIDE), "dubs": dubs,
            "series": d.get("media_type") == "series" or bool(d.get("seasons")),
            "seasons": [{"number": s.get("number"),
                         "episodes": [{"number": e.get("number"), "title": e.get("title"),
                                       "overview": e.get("overview")} for e in s.get("episodes") or []]}
                        for s in d.get("seasons") or []],
            "identity": identity_key(provider, subject, 0, 0),
        }
        self._titles[(provider, subject)] = out["title"] or ""
        year = str(out["year"] or "")[:4]
        meta = {"title": out["title"], "year": int(year) if year.isdigit() else None, "series": out["series"]}
        self._meta[(provider, subject)] = meta
        out["tracker"] = await asyncio.to_thread(self.tracker_states, provider, subject, meta)
        return out

    # ------------------------------------------------------------ releases & subtitles
    def _shape_release(self, provider, subject, season, episode, r: dict, gen: int, wanted=None) -> dict:
        token = self._token("v")
        rel = self._rel[token] = _Release(provider, subject, season, episode, r.get("filename") or "",
                                          r.get("quality"), gen, r["release_id"])
        down = self.is_down(provider, r.get("filename"))
        grade = grade_release(provider, r.get("filename"), r.get("resolution"), r.get("size_bytes"),
                              self._titles.get((provider, subject)) or (self._meta.get((provider, subject)) or {}).get("title"))
        rel.info = {**{k: r.get(k) for k in ("filename", "quality", "resolution", "codec", "language", "size_bytes")},
                    "tier": grade["tier"]}
        return {"release_id": token, "filename": r.get("filename"), "quality": r.get("quality"),
                "resolution": r.get("resolution") or None, "size_bytes": r.get("size_bytes"),
                "codec": r.get("codec"), "language": r.get("language"), "mirrors": r.get("mirrors") or [],
                "host": r.get("host"), "drive_page": _drive_page(r.get("drive_page")), "dash": bool(r.get("dash")), "captions": bool(r.get("captions")),
                "last_played": bool(wanted) and bool(wanted.get("exact")) and wanted.get("provider") == provider
                and wanted.get("subject") == subject and r.get("filename") == wanted.get("filename"),
                "match": similarity(wanted, {**r, "tier": grade["tier"]}, provider) if wanted else 0,
                "tier": grade["tier"], "theatre": grade["theatre"], "other_title": grade["other_title"],
                "rank": grade["rank"], "down": down}

    def is_down(self, provider: str, filename: str | None) -> bool:
        at = self._down.get((provider, filename or ""))
        return at is not None and time.monotonic() - at < DOWN_FOR_S

    def mark_down(self, provider: str, filename: str | None) -> None:
        if len(self._down) > MAX_REMEMBERED:
            self._down.clear()
        self._down[(provider, filename or "")] = time.monotonic()

    async def _fetch_releases(self, provider, subject, season, episode):
        """(releases, bridge generation, why the list may be incomplete or None). The bridge answers
        {"items", "incomplete"}; an older bridge (an Android .so not rebuilt yet) a bare list."""
        b = self.bridge
        gen_before = b.generation
        started = time.monotonic()
        try:
            args = {"provider": provider, "subject": subject, "season": season, "episode": episode}
            try:
                raw = await b.acall("releases", timeout=60, **args)
            except VideoError as e:
                if e.code != "bridge_stopped":
                    raise
                raw = await b.acall("releases", timeout=60, **args)     # it was restarted (new hub addresses): ask again
        except VideoError as e:
            # MovieBox's way of saying a listing has nothing for this episode (an empty placeholder title):
            # an answer, not a failure to retry.
            if provider == "moviebox" and "no stream sources available" in str(e).lower():
                _timing(provider, "releases", started, "no_match", f"s{season}e{episode} n=0")
                return [], max(gen_before, b.generation), None
            _timing(provider, "releases", started, e.code, f"s{season}e{episode}")
            self._hub_trouble(provider, e.code)
            raise
        incomplete = None
        if isinstance(raw, dict):
            incomplete = raw.get("incomplete") or None
            raw = raw.get("items")
        raw = raw or []
        if incomplete:             # answered from an old index or skipped a page: its site may have moved
            self._hub_trouble(provider, "incomplete")
        else:
            self._check_addresses_if_due(provider)
        _timing(provider, "releases", started, "partial" if incomplete else "ok" if raw else "no_match",
                f"s{season}e{episode} n={len(raw)}" + (f" incomplete={incomplete!r}" if incomplete else ""))
        return raw, max(gen_before, b.generation), incomplete

    async def releases(self, provider: str, subject: str, season: int, episode: int) -> dict:
        """One copy's releases of a film / episode. `incomplete` (a reason, or None) says the source could
        not read everything this time (a page it skipped, an index being refreshed): the page asks again,
        it is not "all there is"."""
        valid_subject(provider, subject)
        raw, gen, incomplete = await self._fetch_releases(provider, subject, season, episode)
        wanted = await self._wanted(provider, subject, season, episode)
        items = [self._shape_release(provider, subject, season, episode, r, gen, wanted) for r in raw]
        named = {r["other_title"] for r in items if r["other_title"]}
        if season > 0 and named and await self._episode_titles(provider, subject, season, episode, named):
            for r in items:
                if r["other_title"]:
                    r["other_title"] = None
                    r["rank"][0] = 0 if r["theatre"] else 1
        liked = closest_release([(provider, r) for r in items], wanted) if wanted else None
        pick = liked[1] if liked else choose_release(items)
        return {"items": items, "suggested": pick["release_id"] if pick else None,
                "identity": identity_key(provider, subject, season, episode), "incomplete": incomplete}

    async def _episode_titles(self, provider, subject, season, episode, named: set) -> bool:
        """Whether files named after something else are named after their EPISODE (MovieBox's Panchayat: "Gram
        Panchayat Phulera S01E01", "Case-Mukadma S04E01"), not after another show (its "The Night Manager" id served
        "Zakhm" files for every episode). A neighbouring episode tells: episode titles differ from one episode to
        the next, another show's name stays. Unknown (the neighbour lists nothing to compare): not episode titles."""
        key = (provider, subject, season)
        cache = self.__dict__.setdefault("_ep_titles", {})
        if key in cache:
            return cache[key]
        title = self._titles.get((provider, subject)) or (self._meta.get((provider, subject)) or {}).get("title")
        mine = {work_title(n) for n in named}
        for other in (episode + 1, episode - 1):
            if other < 1:
                continue
            try:
                raw, _, _ = await self._fetch_releases(provider, subject, season, other)
            except VideoError:
                continue
            theirs = {work_title(n) for r in raw if (n := names_other_title(r.get("filename"), title))}
            if theirs:
                cache[key] = not (theirs & mine)
                log.info("%s %s season %s: files named %s / %s -> %s", provider, subject, season, sorted(mine)[:2],
                         sorted(theirs)[:2], "episode titles" if cache[key] else "another title")
                return cache[key]
        return False

    async def _wanted(self, provider, subject, season, episode) -> dict | None:
        """What the viewer plays this film / episode in: their choice (watchtracker.choices), else - for what was
        played before choices were recorded - the file MovieBox's own history names."""
        key = identity_key(provider, subject, season, episode)
        if self.choices_for is not None:
            found = await asyncio.to_thread(self.choices_for, key, self._meta.get((provider, subject)))
            if found:
                return found[0]
        name = await asyncio.to_thread(self._last_filename, provider, subject, season, episode)
        if not name:
            return None
        return {"identity_key": key, "provider": provider, "subject": subject, "season": season, "episode": episode,
                "filename": name, "resolution": resolution_of(name), "basis": "auto", "exact": True}

    def _last_filename(self, provider, subject, season, episode) -> str | None:
        """The file MovieBox-TUI last played for this episode (its history.json), read-only."""
        from watchtracker.adapters import moviebox as mb
        for it in (mb._load_history(self.paths).get("recent") or []):
            if str(it.get("subject_id")) == subject and str(it.get("provider", "")).lower() == provider and \
                    int(it.get("season") or 0) == season and int(it.get("episode") or 0) == episode:
                return it.get("stream_filename")
        return None

    async def _bridge_release(self, token: str, *, refresh: bool = False) -> _Release:
        rel = self._rel.get(token)
        if rel is None:
            raise VideoError("unknown release; open the release list again", 404, "unknown_release")
        if refresh or rel.gen != self.bridge.generation:
            # The bridge restarted (its ids are gone): list the same episode again, same file.
            raw, gen, _ = await self._fetch_releases(rel.provider, rel.subject, rel.season, rel.episode)
            match = next((r for r in raw if r.get("filename") == rel.filename and r.get("quality") == rel.quality),
                         None) or next((r for r in raw if r.get("filename") == rel.filename), None)
            if match is None:
                raise VideoError("this release is no longer offered; open the release list again", 410, "gone")
            rel.gen, rel.bridge_id = gen, match["release_id"]
        return rel

    async def captions(self, token: str) -> list[dict]:
        rel = await self._bridge_release(token)
        try:
            raw = await self.bridge.acall("captions", release_id=rel.bridge_id)
        except VideoError as e:
            if e.code != "not_found":
                raise
            rel = await self._bridge_release(token, refresh=True)
            raw = await self.bridge.acall("captions", release_id=rel.bridge_id)
        out = []
        for c in raw or []:
            t = self._token("c")
            self._cap[t] = _Caption(token, c.get("name") or "", rel.gen, c["caption_id"])
            out.append({"caption_id": t, "name": c.get("name")})
        return out

    async def _bridge_caption(self, token: str, release_token: str) -> str:
        cap = self._cap.get(token)
        if cap is None or cap.release != release_token:
            raise VideoError("unknown subtitle; open the subtitle list again", 404, "unknown_caption")
        rel = self._rel[release_token]
        if cap.gen != rel.gen:
            raw = await self.bridge.acall("captions", release_id=rel.bridge_id)
            match = next((c for c in raw or [] if c.get("name") == cap.name), None)
            if match is None:
                raise VideoError("this subtitle is no longer offered; open the subtitle list again", 410, "gone")
            cap.gen, cap.bridge_id = rel.gen, match["caption_id"]
        return cap.bridge_id

    # ------------------------------------------------------------ playback
    def _check_slots(self, key):
        for j in self.jobs.active():
            # A double click is one request - but only while that one is still opening;
            # once mpv plays (or has closed), Play again is a new session.
            if j.kind == "video" and j.target.get("video", {}).get("identity") == key and \
                    (j.state == "resolving" or (j.state == "launching" and time.time() - j.created_at < DEDUPE_S)):
                return j
        if sum(1 for j in self.jobs.active() if j.kind == "video") >= MAX_ACTIVE:
            raise VideoError(f"{MAX_ACTIVE} MovieBox players are already starting or open", 409, "too_many")
        return None

    async def play(self, release_token: str, caption_token: str | None = None, *, from_start: bool = False,
                   label: str | None = None):
        if not self.available:
            raise VideoError(self.reason, 503, "video_unavailable")
        rel = self._rel.get(release_token)
        if rel is None:
            raise VideoError("unknown release; open the release list again", 404, "unknown_release")
        if caption_token is not None:
            cap = self._cap.get(caption_token)
            if cap is None or cap.release != release_token:
                raise VideoError("unknown subtitle; open the subtitle list again", 404, "unknown_caption")
        key = identity_key(rel.provider, rel.subject, rel.season, rel.episode)
        dup = self._check_slots(key)
        if dup is not None:
            return dup
        saved = self._saved([(rel.provider, rel.subject, rel.season, rel.episode)])
        if saved is not None and saved.release == rel.filename:
            return await self.play_download(saved.id, from_start=from_start)
        self._newest_request()
        job = self._new_job(rel.provider, rel.subject, rel.season, rel.episode, label)
        job._loop = asyncio.get_running_loop()
        job._task = job._loop.create_task(self._run(job, release_token, caption_token, from_start, basis="chosen"))
        return job

    def _newest_request(self) -> None:
        """Playing something else while a request is still looking for its stream: the newer one wins."""
        if self.player_host is not None or getattr(self.jobs, "stop_others", None) is None:
            return
        for j in self.jobs.active():
            if j.kind == "video" and j.pid is None and j._task is not None and not j._task.done():
                j._stopping = True
                j.message = "replaced by a newer request"
                j._task.cancel()

    async def play_identity(self, key: str, *, from_start: bool = False, label: str | None = None):
        """Play from the library (History, Continue Watching, title pages): MovieBox's
        last-played file for the episode, else the best release."""
        if not self.available:
            raise VideoError(self.reason, 503, "video_unavailable")
        parts = parse_key(key)
        if parts is None or parts[0] not in PROVIDERS:
            raise VideoError("Play this title in MovieBox-TUI (.\\run-moviebox.ps1); the website plays MovieBox "
                             "and 4KHDHub titles.", 409, "play_in_app")
        provider, subject, season, episode = parts
        valid_subject(provider, subject)
        dup = self._check_slots(key)
        if dup is not None:
            return dup
        self._newest_request()
        job = self._new_job(provider, subject, season, episode, label)
        job._loop = asyncio.get_running_loop()
        job._task = job._loop.create_task(self._run_identity(job, from_start))
        return job

    # ------------------------------------------------------------ downloads
    def _downloads_active(self, items: list) -> None:
        tell = getattr(self.player_host, "downloads_active", None)
        if tell is not None:
            tell([{"title": d.title + (f" S{d.season:02d}E{d.episode:02d}" if d.season or d.episode else ""),
                   "done": d.done, "size": d.size or 0, "note": d.note or ""} for d in items])

    async def continue_downloads(self) -> None:
        """The phone app has started: what it was downloading when it ended goes on (once there is a network)."""
        for _ in range(240):
            left = await asyncio.to_thread(self.downloads.unfinished)
            if not left:
                return
            for d in left:
                try:
                    await self.resume_download(d.id)
                except VideoError as e:
                    log.info("download %s was not continued: %s", d.id, e)
                    if e.code == "gone":
                        d.interrupted, d.error = False, str(e)
            await asyncio.sleep(60)

    async def resume_download(self, download_id: str) -> dict:
        """Go on with a stopped or failed download: the same file, found again in the source's current list."""
        d = self.downloads.get(download_id)
        if d is None:
            raise VideoError("no download with that id", 404, "not_found")
        if d.state in ("queued", "downloading", "complete"):
            return d.dto()
        res = await self.releases(d.provider, d.subject, d.season, d.episode)
        hit = next((r for r in res["items"] if r["filename"] == d.release), None)
        if hit is None:
            raise VideoError("its source does not offer this file any more; delete it and choose another release",
                             410, "gone")
        return await self.download(hit["release_id"])

    async def _offline_source(self, release_token: str) -> tuple[str, list, dict]:
        """For a film to watch without a network: (address, headers, what its player needs then: title, year,
        kind, and MovieBox's subtitles, which are not in the file)."""
        info: dict = {}
        caption = None
        rel = self._rel[release_token]
        if rel.provider == "moviebox":
            try:
                listed = await asyncio.wait_for(self.captions(release_token), 20)
                caption = next((c["caption_id"] for c in listed if (c.get("name") or "").lower().startswith("en")), None)
            except (VideoError, asyncio.TimeoutError):
                pass                                  # a film without subtitles is better than none
        for attempt in (1, 2):
            rel = await self._bridge_release(release_token, refresh=attempt == 2)
            try:
                cid = await self._bridge_caption(caption, release_token) if caption else None
                res = await self.bridge.acall("stream", timeout=90, release_id=rel.bridge_id,
                                              **({"caption_id": cid} if cid else {}))
                break
            except VideoError as e:
                if attempt == 1 and e.code in ("not_found", "bridge_stopped"):
                    continue
                raise
        try:
            if res.get("dash"):
                raise VideoError("this release is a stream, not a file; choose another one to download", 409, "not_a_file")
            info = {"name": res.get("title"), "year": res.get("year"), "stype": res.get("stype")}
            sub = res.get("subtitle_file")
            if sub and Path(sub).is_file():           # the bridge removes its copy with the stream
                info["subtitle_text"] = (Path(sub).suffix or ".srt", await asyncio.to_thread(Path(sub).read_bytes))
            raw = res.get("headers") or {}
            return res["url"], list(raw.items()) if isinstance(raw, dict) else [tuple(h) for h in raw], info
        finally:
            if res.get("stream_id") is not None:
                try:
                    await self.bridge.acall("stream_close", timeout=15, stream_id=res["stream_id"])
                except VideoError:
                    pass

    async def prepare(self, release_token: str) -> dict:
        """The title page settled on this version: have its link found before Play is pressed. One at a time, and a
        failure says nothing (Play asks again, and reports what is wrong then)."""
        done = self.__dict__.setdefault("_prepared", {})
        if (not self.available or release_token not in self._rel or self.__dict__.get("_preparing")
                or time.monotonic() - done.get(release_token, -1e9) < 8 * 60):
            return {"started": False}
        self._preparing = True
        try:
            rel = await self._bridge_release(release_token)
            began = time.monotonic()
            await self.bridge.acall("prepare", timeout=60, release_id=rel.bridge_id)
            done[release_token] = time.monotonic()
            _timing(rel.provider, "prepare", began, "ok")
        except VideoError as e:
            log.info("prepare: %s", e)
            return {"started": False}
        finally:
            self._preparing = False
        return {"started": True}

    async def warm_identity(self, key: str) -> None:
        """Continue Watching's next play of this title: find the file it would choose and have its link ready."""
        parts = parse_key(key)
        if not self.available or parts is None or parts[0] not in PROVIDERS:
            return
        provider, subject, season, episode = parts
        valid_subject(provider, subject)
        if self.on_phone and self._saved(await self._same_episode(provider, subject, season, episode)) is not None:
            return                                     # downloaded: nothing to fetch
        wanted = await self._wanted(provider, subject, season, episode)
        copies = [(wanted["provider"], wanted["subject"])] if wanted else []
        for p, s in dict.fromkeys([*copies, (provider, subject)]):
            res = await self.releases(p, s, season, episode)
            if wanted:
                hit = closest_release([(p, r) for r in res["items"]], wanted)
                pick = hit[1] if hit else None
            else:
                pick = next((r for r in res["items"] if r["release_id"] == res["suggested"]), None)
            if pick is not None:
                await self.prepare(pick["release_id"])
                return

    async def _resolve_url(self, release_token: str) -> tuple[str, list]:
        for attempt in (1, 2):
            rel = await self._bridge_release(release_token, refresh=attempt == 2)
            try:
                res = await self.bridge.acall("resolve", timeout=90, release_id=rel.bridge_id)
                return res["url"], [tuple(h) for h in res.get("headers") or []]
            except VideoError as e:
                if attempt == 1 and e.code in ("not_found", "bridge_stopped"):
                    continue
                raise
        raise VideoError("this release could not be resolved", 502, "no_stream")

    async def download(self, release_token: str) -> dict:
        """Download a release into downloads/video (big remuxes, slow hosts)."""
        rel = self._rel.get(release_token)
        if rel is None:
            raise VideoError("unknown release; open the release list again", 404, "unknown_release")
        info, sub = {}, None
        if self.on_phone:
            url, headers, info = await self._offline_source(release_token)
            sub = info.pop("subtitle_text", None)
            info["poster"] = (self._groups_poster(rel.provider, rel.subject))
        else:
            url, headers = await self._resolve_url(release_token)
        loop = asyncio.get_running_loop()

        def refresh():
            return asyncio.run_coroutine_threadsafe(self._resolve_url(release_token), loop).result(timeout=150)

        title = self._titles.get((rel.provider, rel.subject)) or info.get("name") or rel.filename
        try:
            d = self.downloads.start(provider=rel.provider, subject=rel.subject, season=rel.season,
                                     episode=rel.episode, title=title, release=rel.filename, url=url,
                                     headers=headers, filename=rel.filename, refresh=refresh, info=info)
        except RuntimeError as e:
            raise VideoError(str(e), 409, "busy") from None
        if sub is not None and not d.info.get("subtitle"):
            name = d.path.name + sub[0]
            d.path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread((d.path.parent / name).write_bytes, sub[1])
            d.info["subtitle"] = name
            self.downloads._write_sidecar(d)
        return d.dto()

    async def inspect(self, release_token: str) -> dict:
        """The release's real tracks (codec, resolution, audio languages, subtitles): labels are often wrong."""
        if release_token not in self._rel:
            raise VideoError("unknown release; open the release list again", 404, "unknown_release")
        cache = self.__dict__.setdefault("_inspected", {})
        if release_token in cache:
            return cache[release_token]
        url, headers = await self._resolve_url(release_token)
        ffmpeg = self.paths.root / "vendor" / "ffmpeg" / "ffmpeg.exe"
        try:
            info = await asyncio.to_thread(release_probe.inspect, ffmpeg, url, headers)
        except release_probe.InspectError as e:
            raise VideoError(f"could not read this file: {e}", 502, "inspect_failed") from None
        except OSError as e:
            raise VideoError(f"could not read this file: {e}", 502, "inspect_failed") from None
        cache[release_token] = info
        return info

    def list_downloads(self, provider: str | None = None, subject: str | None = None) -> dict:
        items = self.downloads.list(provider, subject)
        for d in items:                        # the address is kept; the page gets this run's path to the picture
            d["poster"] = self.images.register(d["poster"], POSTER) if d["poster"] else None
        return {"items": items, **({"free_bytes": self.downloads.free()} if subject is None else {})}

    def cancel_download(self, download_id: str, delete: bool) -> dict:
        if not self.downloads.cancel(download_id, delete=delete):
            raise VideoError("no download with that id", 404, "not_found")
        return {"ok": True}

    async def play_download(self, download_id: str, *, from_start: bool = False):
        d = self.downloads.get(download_id)
        if d is None:
            raise VideoError("no download with that id", 404, "not_found")
        key = identity_key(d.provider, d.subject, d.season, d.episode)
        dup = self._check_slots(key)
        if dup is not None:
            return dup
        self._titles.setdefault((d.provider, d.subject), d.title)
        job = self._new_job(d.provider, d.subject, d.season, d.episode, d.title or None)
        job._task = asyncio.get_running_loop().create_task(self._run_download(job, d, from_start))
        return job

    async def _run_download(self, job, d, from_start: bool):
        t = job.target["video"]
        job._loop = asyncio.get_running_loop()
        try:
            waited = 0.0
            while d.state == "downloading" and not d.dto()["playable"] and waited < 180:
                job.emit("status", message=f"downloading: {d.done / 2**20:.0f} MB so far")
                await asyncio.sleep(1.0)
                waited += 1.0
            if d.state not in ("downloading", "complete") or not d.path.is_file():
                raise VideoError(d.error or "the download is not available; download it again", 409, "not_ready")
            start = 0.0
            if not from_start:
                start = await asyncio.to_thread(self.resume_for, t["identity"],
                                                self._meta.get((t["provider"], t["subject"]))) or 0.0
            job.emit("resume", start_s=start, from_start=from_start)
            await asyncio.to_thread(self.jobs.ensure_daemon)
            if self.player_host is not None:
                self._play_file_native(job, d, start)
                return
            res = await self._launch(job, "play_file", provider=d.provider, subject=d.subject,
                                     season=d.season, episode=d.episode, path=str(d.path.resolve()),
                                     growing=d.state != "complete", resume_seconds=int(round(start)),
                                     **self._test_play_args(job))
            job.label = res.get("title") or job.label
            if t["season"] > 0 or t["episode"] > 0:
                job.label += f" S{t['season']:02d}E{t['episode']:02d}"
            job.start = float(start)
            job.state = "launching"
            self.jobs.attach(job, int(res["pid"]))
            self._supersede(job)
            job.emit("launched", pid=res["pid"], host="downloaded file", source_label="Downloaded",
                     start_s=res.get("resume_seconds") or 0)
        except asyncio.CancelledError:
            job.state, job.message = "cancelled", "cancelled"
            raise
        except VideoError as e:
            job.state, job.message = "failed", str(e)
            job.emit("failed", error=job.message, code=e.code)
        except Exception as e:  # noqa: BLE001 - reported to the page, logged here
            log.exception("download play job %s failed", job.id)
            job.state, job.message = "failed", f"{type(e).__name__}: {e}"
            job.emit("failed", error=job.message)

    def _play_file_native(self, job, d, start: float) -> None:
        """A finished download in the phone's player. Nothing here needs a network."""
        title = d.info.get("name") or d.title
        sub = d.info.get("subtitle")
        job.label = title + (f" S{d.season:02d}E{d.episode:02d}" if d.season or d.episode else "")
        job.start, job.state = float(start), "launching"
        handle = self._open_native(job, {
            "url": d.path.resolve().as_uri(), "headers": {}, "start_s": float(start), "audio_lang": None, "mime": None,
            "title": title + (f" · S{d.season:02d}E{d.episode:02d}" if d.episode else ""),
            "show": f"title:{(title or '').strip().lower()}",
            "subtitles": [{"path": str(d.path.parent / sub), "lang": "en", "label": "English", "default": True}] if sub else []},
            d.provider, d.subject, d.season, d.episode, d.info)
        job.emit("launched", pid=job.pid, host="downloaded file", source_label="Downloaded",
                 start_s=int(round(start)), player="native")
        rel = _Release(d.provider, d.subject, d.season, d.episode, d.release, None, 0, "", {"filename": d.release})
        self._follow_native(job, rel, handle)

    def _open_native(self, job, req: dict, provider, subject, season, episode, about: dict):
        """Open the player screen for a job, with the identity MovieBox gives mpv (provider / subject / season /
        episode, and the seed meta title / type / year)."""
        handle = self.player_host.open(req, {
            "moviebox": {"provider": provider, "subject_id": subject, "season": int(season or 0), "episode": int(episode or 0)},
            "meta": {"title": about.get("name"), "stype": about.get("stype"), "release_year": about.get("year")}})
        handle.discard_events()                     # the job watches the handle's state, not its event stream
        self.jobs.attach_handle(job, handle)
        return handle

    def _new_job(self, provider, subject, season, episode, label):
        key = identity_key(provider, subject, season, episode)
        tag = f" S{season:02d}E{episode:02d}" if season > 0 or episode > 0 else ""
        job = self.jobs.register(kind="video", target={"video": {"provider": provider, "subject": subject,
                                                                  "season": season, "episode": episode,
                                                                  "identity": key}},
                                 label=label or (self._titles.get((provider, subject)) or "MovieBox title") + tag, start=0.0,
                                 state="resolving")
        if season > 0 or episode > 0:
            job.episode = float(episode)
        return job

    def _saved(self, keys):
        """A finished download of one of these (provider, subject, season, episode), on the phone."""
        return self.downloads.finished(keys) if self.on_phone else None

    async def _same_episode(self, provider, subject, season, episode) -> list[tuple]:
        """The film / episode as every known source names it (what the library links, and the last search's group)."""
        keys = [(provider, subject, season, episode)]
        keys += [(c["provider"], c["subject"], season, episode) for c in self._groups.get((provider, subject)) or []]
        if self.same_titles is not None:
            try:
                titles = await asyncio.to_thread(self.same_titles, identity_key(provider, subject, season, episode))
                keys += [(p, s, season, episode) for p, s in titles]
            except Exception:  # noqa: BLE001 - this source's own download is still found
                log.exception("linked titles of %s %s", provider, subject)
        return list(dict.fromkeys(keys))

    async def _run_identity(self, job, from_start, wanted: dict | None = None, ready=None):
        t = job.target["video"]
        try:
            if self.on_phone:                # downloaded: no network, no mobile data
                saved = self._saved(await self._same_episode(t["provider"], t["subject"], t["season"], t["episode"]))
                if saved is not None:
                    await self._run_download(job, saved, from_start)
                    return
            job._allow_lower = True
            job.emit("resolving", stage="releases")
            if wanted is None:
                wanted = await self._wanted(t["provider"], t["subject"], t["season"], t["episode"])
            job._wanted = wanted
            provider, pick = (await ready if ready is not None else None) or await self._pick_for(job, wanted)
            if pick is None:
                raise VideoError("no source has a release of this title right now", 502, "no_stream")
            job.emit("release", filename=pick["filename"], quality=pick["quality"], last_played=pick["last_played"],
                     provider=provider)
        except asyncio.CancelledError:
            job.state, job.message = "cancelled", job.message or "cancelled"
            raise
        except VideoError as e:
            job.state, job.message = "failed", str(e)
            job.emit("failed", error=job.message)
            return
        except Exception as e:  # noqa: BLE001 - reported to the page, logged here
            log.exception("video job %s failed", job.id)
            job.state, job.message = "failed", f"{type(e).__name__}: {e}"
            job.emit("failed", error=job.message)
            return
        await self._run(job, pick["release_id"], None, from_start, basis="auto")

    async def _pick_for(self, job, wanted: dict | None) -> tuple[str, dict | None]:
        """The release Continue Watching / History plays: the one played before; else the one most like it - from
        that source, from this copy, then from the title's other sources; else the best of what there is."""
        t = job.target["video"]
        own = (t["provider"], t["subject"])
        if wanted is None:
            res = await self.releases(*own, t["season"], t["episode"])
            pick = next((r for r in res["items"] if r["release_id"] == res["suggested"]), None)
            if pick is not None:
                return t["provider"], pick
            everywhere = await self._fallback_candidates(job)
            pool = [(p, r) for p, r in everywhere if playable(r)] or everywhere
            return max(pool, key=lambda pr: pr[1].get("rank") or []) if pool else (t["provider"], None)
        # The copy it was played from, then this one (they are usually the same).
        near: list[tuple[str, dict]] = []
        first_error = None
        for provider, subject in dict.fromkeys([(wanted["provider"], wanted["subject"]), own]):
            try:
                valid_subject(provider, subject)
                res = await self.releases(provider, subject, t["season"], t["episode"])
            except VideoError as e:
                first_error = first_error or e
                continue
            items = [(provider, r) for r in res["items"]]
            near += items
            hit = closest_release(items, wanted)
            if hit is not None and (hit[1].get("filename") == wanted.get("filename") or not wanted.get("exact")):
                return hit
        hit = closest_release(near, wanted)
        if hit is None:
            job.emit("status", message="Looking for the same quality on the other sources")
            everywhere = await self._fallback_candidates(job)
            hit = closest_release(everywhere, wanted)
            if hit is None:
                pool = [(p, r) for p, r in everywhere or near if playable(r)] or everywhere or near
                if not pool:
                    if first_error is not None:
                        raise first_error
                    return t["provider"], None
                want = _bucket(wanted.get("resolution") or resolution_of(wanted.get("filename")))
                # The nearest resolution (a lower one before a higher one), then the best made.
                hit = min(pool, key=lambda pr: (abs(_bucket(pr[1].get("resolution")) - want),
                                                _bucket(pr[1].get("resolution")) > want,
                                                [-x for x in pr[1].get("rank") or []]))
        if wanted.get("exact"):
            job.emit("status", message=f"The release you played is not offered now; playing {hit[1].get('quality') or 'another one'}"
                                       f" from {PROVIDER_LABEL.get(hit[0], hit[0])}")
        return hit

    async def _fallback_candidates(self, job) -> list[tuple[str, dict]]:
        """Every release of the job's film / episode that could replace one that would not open: this
        copy's, then the other sources' copies of the title (the search-all group), as (provider, release)."""
        t = job.target["video"]
        copies = [(t["provider"], t["subject"])]
        group = self._groups.get((t["provider"], t["subject"]))
        if not group:
            # Opened from Continue Watching / History: nobody has searched for its other sources in this run.
            try:
                group = (await asyncio.wait_for(self.copies(t["provider"], t["subject"]), FALLBACK_COPIES_S))["items"]
            except Exception as e:  # noqa: BLE001 - more sources are a bonus: this one's releases are still tried
                log.info("fallback: the other sources of %s are unknown (%s)", t["identity"], type(e).__name__)
                group = []
        for c in group:
            k = (c["provider"], c["subject"])
            if k not in copies:
                copies.append(k)
        copies = copies[:FALLBACK_COPIES + 1]

        async def listed(provider, subject):
            started = time.monotonic()
            try:
                res = await asyncio.wait_for(self.releases(provider, subject, t["season"], t["episode"]), FALLBACK_LIST_S)
            except asyncio.TimeoutError:
                _timing(provider, "releases", started, "timeout", "fallback")
                return []
            except VideoError:
                return []
            return [(provider, r) for r in res["items"]]
        lists = await asyncio.gather(*(listed(p, s) for p, s in copies))
        return [x for lst in lists for x in lst]

    async def _next_release(self, job, from_start: bool, failed_file: str, why: str, failed_provider: str | None = None) -> bool:
        """After a release would not open: play another of the same or better resolution, from this
        source or another source's copy of the title (the closest resolution first, then the best made).
        False if there is none; a lower quality or a theatre recording is never picked for the viewer."""
        t = job.target["video"]
        failed_provider = failed_provider or t["provider"]
        label = PROVIDER_LABEL.get(failed_provider, failed_provider)
        job.details.append({"provider": label, "reason": f"{failed_file or 'this release'}: {why}"})
        if job._stopping:
            return False
        job._failed_hubs = getattr(job, "_failed_hubs", 0) + (failed_provider in HUB_ENV)
        if len(job._tried) >= (MAX_CONTINUE_ATTEMPTS if job._allow_lower else MAX_RELEASE_ATTEMPTS):
            return False
        candidates = await self._fallback_candidates(job)
        if not candidates or job._stopping:           # the viewer left meanwhile
            return False
        if job._min_resolution is None:
            failed = next((r for p, r in candidates if p == failed_provider and r.get("filename") == failed_file), None)
            job._min_resolution = (failed or {}).get("resolution") or resolution_of(failed_file) or 0
            if job._wanted is None and failed is not None:
                job._wanted = {**failed, "provider": failed_provider}
        rest = [(p, r) for p, r in candidates if f"{p}|{r.get('filename')}" not in job._tried
                and not r.get("theatre") and not r.get("down") and not r.get("other_title")]
        fit = [(p, r) for p, r in rest if (r.get("resolution") or 0) >= job._min_resolution]
        # The hub sites share their file hosts (HubCloud, GDFlix): when two of their releases failed, MovieBox's own
        # servers come first. 2026-12-12: all four tries went to HubCloud and MovieBox's 1080p was never asked.
        hubs_last = job._failed_hubs >= 2
        fit.sort(key=lambda pr: (hubs_last and pr[0] in HUB_ENV, (pr[1].get("resolution") or 0) - job._min_resolution,
                                 -similarity(job._wanted or {}, pr[1], pr[0]), [-x for x in pr[1].get("rank") or []]))
        if not fit and job._allow_lower:          # Continue / History: a lower quality rather than nothing, best first
            fit = sorted(rest, key=lambda pr: (-(pr[1].get("resolution") or 0), [-x for x in pr[1].get("rank") or []]))
        if not fit:
            if rest:
                job.details.append({"provider": label, "reason": f"{len(rest)} lower-quality release(s) left; "
                                                                 "pick one on the title page if you want it"})
            return False
        provider, pick = fit[0]
        where = "" if provider == t["provider"] else f" on {PROVIDER_LABEL.get(provider, provider)}"
        lower = " (a lower quality: nothing better opens right now)" \
            if (pick.get("resolution") or 0) < job._min_resolution else ""
        job.emit("status", message=f"That release would not open; trying {pick.get('filename') or 'the next one'}{where}{lower}")
        job.emit("release", filename=pick.get("filename"), quality=pick.get("quality"), last_played=False, fallback=True,
                 provider=provider)
        await self._run(job, pick["release_id"], None, from_start, basis="fallback")
        return True

    def _open_failed(self, job, from_start, filename, code, provider=None, proc=None):
        """mpv could not open the stream (called on the jobs thread, see Jobs._monitor)."""
        error = (getattr(getattr(proc, "handle", None), "error", None) or {}).get("code")
        self.mark_down(provider or job.target["video"]["provider"], filename)

        async def fallback():
            why = "mpv could not open it" if self.player_host is None else "the player could not open it"
            if error == "not_seekable":
                why = "its server cannot seek"
            try:
                found = await self._next_release(job, from_start, filename, why, provider)
            except asyncio.CancelledError:
                job.state, job.message = "cancelled", job.message or "cancelled"
                raise
            except Exception as e:  # noqa: BLE001 - a job may never be left resolving for ever
                log.exception("video job %s: fallback failed", job.id)
                job.state, job.message = "failed", f"{type(e).__name__}: {e}"
                job.emit("failed", error=job.message)
                return
            if not found:
                if job._stopping:
                    job.state, job.message = "cancelled", job.message or "cancelled"
                    return
                job.state, job.message = "failed", f"{why} (exit {code}), and no other release " + \
                    ("worked" if job._allow_lower else "of this quality worked")
                job.emit("failed", error=job.message)
                if self.player_host is not None:
                    self.player_host.nothing_follows()
        try:
            job._task = asyncio.run_coroutine_threadsafe(fallback(), job._loop)
        except RuntimeError:                  # the website is shutting down: its loop is closed
            job.state, job.message = "failed", "the website is shutting down"

    async def _launch(self, job, op: str, **args) -> dict:
        """The bridge call that starts mpv. Cancelled or timed out, the bridge may still start one: whatever pid
        arrives then is a player nobody asked for any more, and is ended at once."""
        call = asyncio.ensure_future(self.bridge.acall(op, timeout=90, **args))
        try:
            return await asyncio.shield(call)
        except asyncio.CancelledError:
            def unwanted(f):
                if not f.cancelled() and f.exception() is None:
                    self._end_unwanted(f.result())
            call.add_done_callback(unwanted)
            raise

    @staticmethod
    def _end_unwanted(res) -> None:
        pid = res.get("pid") if isinstance(res, dict) else None
        if pid:
            log.info("player %s was started for a cancelled request; ending it", pid)
            threading.Thread(target=player_ctl.stop, args=(int(pid),), daemon=True, name="end-unwanted-player").start()

    def _supersede(self, job) -> None:
        supersede = getattr(self.jobs, "supersede", None)
        if supersede is not None:
            threading.Thread(target=supersede, args=(job,), daemon=True, name="end-previous-player").start()

    def _remember_playing(self, job, rel: "_Release", basis: str) -> None:
        """Called once playback has really started (jobs thread)."""
        if self.record_choice is None:
            return
        try:
            self.record_choice(rel.provider, rel.subject, rel.season, rel.episode, rel.info, basis)
        except Exception:  # noqa: BLE001 - a preference must never disturb playback
            log.exception("job %s: could not remember the release", job.id)

    async def _run(self, job, release_token, caption_token, from_start, basis="auto"):
        t = job.target["video"]
        known = self._rel.get(release_token)
        filename = known.filename if known else ""
        rel_provider = known.provider if known else t["provider"]
        if f"{rel_provider}|{filename}" not in job._tried:
            job._tried.append(f"{rel_provider}|{filename}")
        job._loop = asyncio.get_running_loop()
        tried: dict = {}
        try:
            start = getattr(job, "_start_at", None) or 0.0      # goes on for a film whose link died
            if not from_start and not start:
                start = await asyncio.to_thread(self.resume_for, t["identity"],
                                                self._meta.get((t["provider"], t["subject"]))) or 0.0
            job.emit("resume", start_s=start, from_start=from_start)
            await asyncio.to_thread(self.jobs.ensure_daemon)
            job.emit("resolving", stage="stream")
            res = None
            for attempt in (1, 2):
                rel = await self._bridge_release(release_token, refresh=attempt == 2)
                cid = await self._bridge_caption(caption_token, release_token) if caption_token else None
                began = time.monotonic()
                op = "play" if self.player_host is None else "stream"
                try:
                    if self.player_host is None:
                        res = await self._launch(job, "play", release_id=rel.bridge_id,
                                                 resume_seconds=int(round(start)), need_seek=start >= NEED_SEEK_S,
                                                 **({"caption_id": cid} if cid else {}),
                                                 **self._test_play_args(job))
                    else:        # the TV: the bridge only resolves (URL, headers, subtitle file); the screen plays it
                        res = await self.bridge.acall("stream", timeout=90, release_id=rel.bridge_id,
                                                      **({"caption_id": cid} if cid else {}))
                    _timing(rel_provider, op, began, "ok")
                    break
                except VideoError as e:
                    _timing(rel_provider, op, began, e.code)
                    # A restart between listing and playing: list again once, same file.
                    if attempt == 1 and e.code in ("not_found", "bridge_stopped"):
                        job.emit("status", message="the MovieBox bridge restarted; finding the release again")
                        continue
                    raise
            job.label = res.get("title") or job.label
            if t["season"] > 0 or t["episode"] > 0:
                job.label += f" S{t['season']:02d}E{t['episode']:02d}"
            job.start = float(start)
            job.state = "launching"
            # (the handle of this attempt: by the time it is called the job has let go of it)
            job._on_open_failed = lambda code: self._open_failed(job, from_start, filename, code, rel_provider, tried.get("proc"))
            job._on_playing = lambda: self._remember_playing(job, rel, basis)
            if self.player_host is not None:
                self._launch_tv(job, res, start, rel, caption_token, release_token)
                tried["proc"] = job._proc
                return
            self.jobs.attach(job, int(res["pid"]))
            self._supersede(job)
            job.emit("launched", pid=res["pid"], host=res.get("host"), source_label=res.get("source_label"),
                     dash=res.get("dash"), via_sidecar=res.get("via_sidecar"), subtitle=res.get("subtitle"),
                     subtitle_downloaded=bool(res.get("subtitle_file")), start_s=res.get("resume_seconds") or 0)
            log.info("video job %s: mpv pid %s for %s at %ss (dash=%s sidecar=%s subtitle=%s)", job.id, res["pid"],
                     t["identity"], res.get("resume_seconds"), res.get("dash"), res.get("via_sidecar"),
                     res.get("subtitle"))
            self._follow_episodes(job, rel)
        except asyncio.CancelledError:
            job.state, job.message = "cancelled", job.message or "cancelled"
            raise
        except VideoError as e:
            if e.code in TRY_NEXT_RELEASE:
                if e.code != "timeout":                  # slow now, not gone
                    self.mark_down(rel_provider, filename)
                if await self._next_release(job, from_start, filename, str(e), rel_provider):
                    return
            job.state, job.message = "failed", str(e)
            job.emit("failed", error=job.message, code=e.code)
        except Exception as e:  # noqa: BLE001 - reported to the page, logged here
            log.exception("video job %s failed", job.id)
            job.state, job.message = "failed", f"{type(e).__name__}: {e}"
            job.emit("failed", error=job.message)

    # ------------------------------------------------------------ next / previous episode from the player
    def _follow_episodes(self, job, rel: "_Release") -> None:
        """A show's episode in mpv: give the player the season's episodes (its Next / Previous / Episodes menu and the
        "Up next" card), and play what follows - the one the viewer picks there, or the next one when this one ran to
        its end - from the same source, in the same quality (2026-12-08: a finished episode just closed the player)."""
        t = job.target["video"]
        if t["season"] <= 0 or self.player_host is not None or job.pid is None:
            return
        task = asyncio.get_running_loop().create_task(self._episode_session(job, rel, job.pid))
        self._tv_tasks.add(task)
        task.add_done_callback(self._tv_tasks.discard)

    async def _episode_list(self, provider: str, subject: str) -> list[tuple[int, int]]:
        """(season, episode) of every episode this copy or the title's other copies list."""
        found: set[tuple[int, int]] = set()
        sources = []
        try:
            sources.append(await asyncio.wait_for(self.bridge.acall("details", provider=provider, subject=subject), 30))
        except Exception as e:  # noqa: BLE001 - the other copies may still know
            log.info("episode list %s %s: %s", provider, subject, e)
        for c in self._groups.get((provider, subject)) or []:
            hit = self._season_cache.get((c["provider"], c["subject"]))
            if hit is not None:
                sources.append(hit[1])
        for d in sources:
            for s in (d or {}).get("seasons") or []:
                n = s.get("number")
                if isinstance(n, int) and n > 0:
                    found.update((n, e["number"]) for e in s.get("episodes") or [] if isinstance(e.get("number"), int))
        return sorted(found)

    async def _episode_session(self, job, rel: "_Release", pid: int) -> None:
        t = job.target["video"]
        season, episode = t["season"], t["episode"]
        try:
            every = await self._episode_list(t["provider"], t["subject"])
        except Exception:  # noqa: BLE001 - navigation is a bonus; playback goes on without it
            log.exception("job %s: episode list", job.id)
            return
        # This season, and the first episode of the next one (Next at the end of a season goes on to it).
        items = [x for x in every if x[0] == season]
        later = [x for x in every if x[0] > season]
        if later:
            items.append(later[0])
        if (season, episode) not in items:
            return
        title = self._titles.get((t["provider"], t["subject"])) or ""
        nav = {"nav": "goto", "title": title, "season": season, "episode": episode,
               "subtitle": f"Season {season} · Episode {episode}", "current": items.index((season, episode)) + 1,
               "items": [{"label": f"Episode {e}" if s == season else f"Season {s}, episode {e}"} for s, e in items]}
        pipe = player_ctl.pipe_name(pid)
        playing = {"provider": rel.provider, "subject": rel.subject, "filename": rel.filename, **(rel.info or {}),
                   "exact": False, "basis": "auto"}
        sent = False
        while True:
            goto, sent = await self._wait_for_goto(job, pid, pipe, nav, len(items), sent)
            if goto is None:
                break
            if not 1 <= goto <= len(items) or items[goto - 1] == (season, episode):
                await self._clear_goto(pipe)
                continue
            # Hold this one where it is: the next starts in a new window and ends this one once it plays.
            try:
                await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "pause", True], 2.0)
            except player_ctl.PlayerUnreachable:
                pass
            nxt = self._start_episode(job, items[goto - 1], playing)
            if not await self._report_if_failed(nxt, pipe):
                return
            # It failed and this one plays on (the player cleared its request): listen for the next ask.
        # Ended: did it run to the end of the file? (Autoplay off, the player holds at the end instead.)
        if self.session_eof is None or job.session_id is None:
            return
        reached = None
        for _ in range(20):                  # the tracker writes the session's end a moment after mpv quits
            reached = await asyncio.to_thread(self.session_eof, job.session_id)
            if reached is not None:
                break
            await asyncio.sleep(0.5)
        i = items.index((season, episode))
        if reached and i + 1 < len(items) and not job._stopping:
            log.info("job %s: S%02dE%02d ended; playing the next episode", job.id, season, episode)
            self._start_episode(job, items[i + 1], playing)

    async def _wait_for_goto(self, job, pid: int, pipe: str, nav: dict, count: int, sent: bool):
        """(index the player asked for or None when it ended, whether the list reached it)."""
        while job.pid == pid and job.state in ("launching", "playing"):
            try:
                if not sent:
                    await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "user-data/wt/nav", nav], 2.0)
                    sent = True
                    log.info("job %s: %d episode(s) offered to the player", job.id, count)
                else:
                    value = await asyncio.to_thread(player_ctl.request, pipe, ["get_property", "user-data/wt/goto"], 2.0)
                    if value not in (None, ""):
                        return int(float(value)), sent
            except (player_ctl.PlayerUnreachable, ValueError):
                pass                         # not open yet, closing, or nothing asked (the property is unset)
            await asyncio.sleep(1.0)
        return None, sent

    async def _clear_goto(self, pipe: str) -> None:
        try:
            await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "user-data/wt/goto", ""], 2.0)
        except player_ctl.PlayerUnreachable:
            pass

    def _follow_native(self, job, rel: "_Release", handle) -> None:
        """The same for the app's own player screen: its Next button and "Up next" card, and what they ask for."""
        if job.target["video"]["season"] <= 0:
            return
        task = asyncio.get_running_loop().create_task(self._next_native(job, rel, handle))
        self._tv_tasks.add(task)
        task.add_done_callback(self._tv_tasks.discard)

    async def _next_native(self, job, rel: "_Release", handle) -> None:
        t = job.target["video"]
        here = (t["season"], t["episode"])
        saved = {(d["season"], d["episode"]) for d in self.downloads.list(t["provider"], t["subject"])
                 if d["state"] == "complete"}
        every = sorted(set(await self._episode_list(t["provider"], t["subject"])) | saved)
        target = next((x for x in every if x > here), None)
        if target is None or not handle.alive:
            return
        handle.offer_next(f"S{target[0]:02d}E{target[1]:02d}")
        playing = {"provider": rel.provider, "subject": rel.subject, "filename": rel.filename, **(rel.info or {}),
                   "exact": False, "basis": "auto"}
        # Its release is chosen while this one's credits run: the next episode then only has to be opened.
        ready = None
        while not handle.ended and not await handle.wait_closed(1):
            left = (handle.duration_s or 0) - (handle.position_s or 0)
            if ready is None and handle.duration_s and left < PREPARE_NEXT_S:
                ready = asyncio.ensure_future(self._prepare_episode(job, target, playing))
        if not handle.ended or job._stopping:
            if ready is not None:
                ready.cancel()
            return
        log.info("job %s: S%02dE%02d ended; playing the next episode", job.id, *here)
        nxt = self._start_episode(job, target, playing, ready)
        while nxt.state == "resolving":
            await asyncio.sleep(0.3)
        if nxt.state in ("failed", "cancelled"):
            handle.dismiss()

    async def _prepare_episode(self, job, target: tuple[int, int], playing: dict):
        """(provider, release) the next episode will play; None: look again when it is due."""
        t = job.target["video"]
        quiet = types.SimpleNamespace(emit=lambda *a, **k: None, target={"video": {
            **t, "season": target[0], "episode": target[1],
            "identity": identity_key(t["provider"], t["subject"], *target)}})
        try:
            if self._saved(await self._same_episode(t["provider"], t["subject"], *target)) is not None:
                return None
            return await self._pick_for(quiet, playing)
        except Exception as e:  # noqa: BLE001 - only a head start
            log.info("job %s: the next episode could not be prepared: %s", job.id, e)
            return None

    def _start_episode(self, job, target: tuple[int, int], playing: dict, ready=None):
        """Play another episode of the job's title like Continue does, keeping close to the release played now."""
        t = job.target["video"]
        nxt = self._new_job(t["provider"], t["subject"], target[0], target[1], None)
        nxt._loop = asyncio.get_running_loop()
        nxt._task = nxt._loop.create_task(self._run_identity(nxt, False, wanted=playing, ready=ready))
        return nxt

    async def _report_if_failed(self, nxt, pipe: str) -> None:
        """Keep the player that asked informed while the episode it asked for starts (user-data/wt/switch: its
        loading card shows the line), and when that fails say so there and let the paused one play on."""
        said = None
        lines = {"resolving": "Loading...", "launching": "Starting the episode..."}
        for _ in range(300):
            if nxt.state not in ("resolving", "launching"):
                break
            line = lines[nxt.state]
            if line != said:
                try:
                    await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "user-data/wt/switch", line], 2.0)
                    said = line
                except player_ctl.PlayerUnreachable:
                    pass
            await asyncio.sleep(0.5)
        if nxt.state != "failed":
            return False
        why = " ".join(str(nxt.message or "no source worked").split())[:160]
        try:
            await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "user-data/wt/switch", f"failed:{why}"], 2.0)
            await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "pause", False], 2.0)
        except player_ctl.PlayerUnreachable:
            pass
        await self._clear_goto(pipe)
        return True

    # ------------------------------------------------------------ the TV's player
    async def _relink(self, job, release_token: str, handle) -> dict | None:
        """The address of the film being played has expired (they live for some hours) or its host went away: the
        same file's address again, else another release from the same place. None: the screen asks the viewer."""
        at, rel = handle.position_s or 0.0, self._rel.get(release_token)
        if rel is None:
            return None
        why = "its link stopped working"
        last, handle.relinked_at = handle.relinked_at, at
        if last is None or at - last > RELINK_AGAIN_S:
            try:
                url, headers = await self._resolve_url(release_token)
                log.info("job %s: fresh address for %s at %.0fs", job.id, rel.filename, at)
                return {"url": url, "headers": dict(headers)}
            except VideoError as e:
                why = str(e)
        if not handle.alive or job._stopping:
            return None
        log.info("job %s: %s cannot be reached any more (%s); looking for another release", job.id, rel.filename, why)
        t = job.target["video"]
        nxt = self._new_job(t["provider"], t["subject"], t["season"], t["episode"], None)
        nxt._loop, nxt._allow_lower, nxt._wanted, nxt._start_at = job._loop, True, job._wanted, at
        nxt._tried = [f"{rel.provider}|{rel.filename}"]
        self.mark_down(rel.provider, rel.filename)
        if not await self._next_release(nxt, False, rel.filename, why, rel.provider):
            nxt.state, nxt.message = "failed", "no other release of this title opens right now"
            return None
        return None if nxt.state == "failed" else {"replaced": True}

    def _launch_tv(self, job, res: dict, start: float, rel: "_Release", caption_token, release_token: str) -> None:
        """What `play` + the bridge's mpv launch do on the desktop, for the native player: open the stream in
        the player screen, watch it as the job's process, and give the tracker the identity MovieBox gives mpv
        (provider / subject / season / episode, and the seed meta title / type / year)."""
        raw_headers = res.get("headers") or {}
        headers = dict(raw_headers) if isinstance(raw_headers, dict) else {str(k): str(v) for k, v in raw_headers}
        subs = []
        sub_path, sub_url = res.get("subtitle_file"), res.get("subtitle_url")
        if sub_path or sub_url:
            cap = self._cap.get(caption_token) if caption_token else None
            subs.append({"path" if sub_path else "url": sub_path or sub_url, "lang": None,
                         "label": (cap.name if cap else None) or "Subtitles", "default": True})
        season = res.get("season") if res.get("season") is not None else rel.season
        episode = res.get("episode") if res.get("episode") is not None else rel.episode
        name = res.get("title") or job.label
        if res.get("title") and episode:
            name += f" · S{int(season or 1):02d}E{int(episode):02d}"
        req = {"url": res["url"], "headers": headers, "title": name, "start_s": float(start),
               "subtitles": subs, "audio_lang": None,
               # what the screen remembers the viewer's audio / subtitle choice for (every episode of the show)
               "show": f"title:{(res.get('title') or job.label or '').strip().lower()}",
               "mime": "application/dash+xml" if res.get("dash") and not res.get("via_sidecar") else None}
        handle = self._open_native(job, req, rel.provider, rel.subject, season, episode,
                                   {"name": res.get("title"), "stype": res.get("stype"), "year": res.get("year")})
        if not res.get("via_sidecar"):
            handle.relinker = lambda: self._relink(job, release_token, handle)
        self._follow_native(job, rel, handle)
        job.emit("launched", pid=job.pid, host=urlsplit(res["url"]).hostname, source_label=res.get("source_label"),
                 dash=res.get("dash"), via_sidecar=res.get("via_sidecar"), subtitle=bool(subs),
                 subtitle_downloaded=bool(sub_path), start_s=int(round(start)), player="native")
        log.info("video job %s: native player for %s at %ss (dash=%s sidecar=%s)", job.id,
                 job.target["video"]["identity"], int(round(start)), res.get("dash"), res.get("via_sidecar"))
        if res.get("stream_id") is not None:
            task = asyncio.get_running_loop().create_task(self._close_stream(handle, res["stream_id"]))
            self._tv_tasks.add(task)
            task.add_done_callback(self._tv_tasks.discard)

    async def _close_stream(self, handle, stream_id) -> None:
        """The item is over: let the bridge stop what it started for it (a DASH sidecar)."""
        await handle.wait_closed()
        try:
            await self.bridge.acall("stream_close", timeout=15, stream_id=stream_id)
        except Exception as e:  # noqa: BLE001 - the bridge may have restarted; its sidecar ends by itself then
            log.debug("stream_close %s: %s", stream_id, e)

    def _test_play_args(self, job) -> dict:
        """Tests only: an mpv IPC pipe per job, so a test can quit mpv like a viewer."""
        if self.bridge_env.get("MOVIEBOX_BRIDGE_TEST_OPS") == "1" and self.bridge_env.get("WATCHWEB_TEST_IPC"):
            return {"ipc_pipe": f"\\\\.\\pipe\\watchweb-test-{job.id}"}
        return {}
