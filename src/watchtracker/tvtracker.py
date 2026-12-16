"""tvtracker - the spool writer for the native TV player (port of watchtracker.lua).

On the desktop every Play starts mpv and `watchtracker.lua` (inside mpv) appends
JSON lines to data\\spool\\<instance>.jsonl. On the TV there is no mpv: a native
ExoPlayer screen plays the stream and reports events (contract C1 in docs\\TV.md:
opened / tick / pause / resume / seek / speed / ended / error / closed). This
module turns those events into the SAME spool lines, so the ingester, the
database and every page work unchanged.

What is kept from the Lua script, on purpose:

  * the line format: `fmt` 1, kinds instance / start / load / meta / title /
    play / cp / pause / unpause / stall / unstall / speed / seek / eofr / end /
    bye, the same field names, units and meaning; `iid` + `sid` + a per-instance
    `seq`; `w` (wall ms) and `wa` (anchored);
  * checkpoints: at most one per `checkpoint_interval` while something changes
    (position / pause / stall / speed / duration / a segment), and at once on
    pause, seek, speed change, end of file and close;
  * natural-playback segments: media-time intervals traversed by playback
    itself; a seek closes the current one, so skipped content is never in a
    segment (intro skips are not "seen");
  * viewing time: the wall time that passes while the item is really playing -
    not paused, not buffering, not seeking, not after the end;
  * launcher identity: anime-sh's `identity` (base64url JSON, the very token
    given to mpv as --script-opts watchtracker-identity) and MovieBox's
    provider / subject_id / season / episode plus the seed meta (title, stype,
    release_year), attached to the session that the launcher asked for.

Differences that follow from the platform (docs\\tv\\WP-T.md has the table):

  * one process = one instance (`pid = os.getpid()`), many items over its life,
    so there is a session table keyed by item instead of mpv's single `S`;
  * positions arrive as a 1 s `tick` (not on every video frame), so the events
    that carry a position (pause, seek, speed, ended, closed) first bring the
    accounting up to that position, as mpv's last time-pos would have;
  * `play` (mpv: first playback-restart) is written at `opened` when the host
    gives a position, else with the first tick that has one;
  * no autostart of the ingester (the app runs it in-process).

Nothing here touches the database or the network. The module imports no Android
or Windows-only code.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import threading
import time
from pathlib import Path

log = logging.getLogger("watchtracker.tvtracker")

FORMAT = 1
ANCHOR_REFRESH_S = 600.0       # the Lua script re-anchors wall time to the monotonic clock every 10 minutes
MAX_PENDING = 20000
ROTATE_AFTER_S = 6 * 3600      # a new instance (spool file) between items once the old one is this old ...
ROTATE_AFTER_BYTES = 8 * 1024 * 1024   # ... or this big, so the ingester can archive finished files

# Every tracker of this process (normally one). The ingester runs in the same process on Android, where the
# "is the player process still there?" test always says yes (the player IS this process): it asks here which
# sessions are really open, so a session whose `end` never came (the screen died with it) does not stay
# "Now playing" until Android kills the app (the stuck "Paused ..." bar, 2026-12-15).
_TRACKERS: "list[TvTracker]" = []
_TRACKERS_LOCK = threading.Lock()


def live_session_ids() -> set[str] | None:
    """sids of the sessions open in this process's trackers; None when this process never had one."""
    with _TRACKERS_LOCK:
        trackers = list(_TRACKERS)
    if not trackers:
        return None
    out: set[str] = set()
    for t in trackers:
        with t._lock:
            out.update(s.sid for s in t._sessions.values() if not s.done)
    return out


class Clock:
    """The two clocks the tracker uses: monotonic (for intervals) and wall (for stamps)."""

    def mono(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()


class ManualClock(Clock):
    """A clock that only moves when told to (tests drive the tracker with it)."""

    def __init__(self, wall0: float | None = None):
        self._mono = 1000.0
        self._wall0 = time.time() if wall0 is None else wall0

    def advance(self, seconds: float) -> None:
        self._mono += seconds

    def mono(self) -> float:
        return self._mono

    def wall(self) -> float:
        return self._wall0 + (self._mono - 1000.0)


class ScaledClock(Clock):
    """Real time sped up by `scale` (a fake player that plays faster than the clock on the wall)."""

    def __init__(self, scale: float):
        self.scale = float(scale)
        self._m0, self._w0 = time.monotonic(), time.time()

    def mono(self) -> float:
        return self._m0 + (time.monotonic() - self._m0) * self.scale

    def wall(self) -> float:
        return self._w0 + (time.monotonic() - self._m0) * self.scale


def default_spool_dir(paths=None) -> Path:
    """WATCHTRACKER_SPOOL_DIR if set (as watchtracker.lua and the launchers honour it), else Paths.spool."""
    env = os.environ.get("WATCHTRACKER_SPOOL_DIR")
    if env:
        return Path(env)
    if paths is None:
        from .paths import Paths
        paths = Paths.default()
    return paths.spool


# ---------------------------------------------------------------------------- helpers (ports)

def finite(x):
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return x


def clip(s, n):
    if isinstance(s, str) and len(s) > n:
        return s[:n]
    return s


_B64 = re.compile(r"[A-Za-z0-9_+/=\s-]*")


def b64decode(s: str):
    """Lua's b64decode: url-safe or standard alphabet, padding optional; None if it is not base64."""
    s = re.sub(r"[=\s]", "", s)
    if not _B64.fullmatch(s):
        return None
    import base64
    s = s.replace("+", "-").replace("/", "_")
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except ValueError:
        return None


_URL_KEEP = {"v", "list", "index", "id", "ep", "episode", "season", "s", "e"}
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://(.*)$", re.S)


def sanitize_locator(p):
    """Keep only the parts of a URL that identify content (the Lua sanitize_locator, line for line)."""
    if not isinstance(p, str):
        return None, False
    m = _SCHEME.match(p)
    if not m:
        return p, False
    scheme, rest = m.group(1).lower(), m.group(2)
    if scheme not in ("http", "https", "rtmp", "rtsp", "ytdl"):
        return p, False
    dropped = "#" in rest
    rest = re.sub(r"#.*$", "", rest, flags=re.S)
    authority, path_q = re.match(r"^([^/?]*)(.*)$", rest, re.S).groups()
    if "@" in authority:
        dropped = True
        authority = re.sub(r"^.*@", "", authority)
    path, query = re.match(r"^([^?]*)\??(.*)$", path_q, re.S).groups()
    kept = []
    if query:
        for pair in re.findall(r"[^&]+", query):
            k = pair.split("=", 1)[0]
            if k.lower() in _URL_KEEP:
                kept.append(pair)
            else:
                dropped = True
    out = f"{scheme}://{authority.lower()}{path or ''}"
    if kept:
        out += "?" + "&".join(kept)
    return out, dropped


def _is_network(raw) -> bool:
    return (isinstance(raw, str) and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", raw) is not None
            and not raw.startswith("av://") and not raw.startswith("file://"))


def _safe_name(s, network: bool):
    """mpv names network media after the URL (query included, where signed tokens live)."""
    if not isinstance(s, str):
        return s
    if network:
        s = re.sub(r"[?#].*$", "", s, flags=re.S)
        if _SCHEME.match(s):
            s = sanitize_locator(s)[0]
    return s


def _number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return finite(float(v)) if isinstance(v, float) else v


def _decode_identity(token):
    """(identity dict | None, raw token | None) for what a launcher gave mpv as watchtracker-identity."""
    if isinstance(token, dict):
        return token, None
    if not isinstance(token, str) or not token:
        return None, None
    decoded = b64decode(token)
    ident = None
    if decoded is not None:
        try:
            ident = json.loads(decoded.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            ident = None
    if not isinstance(ident, dict):
        return None, clip(token, 2000)
    return ident, None


# ---------------------------------------------------------------------------- session

class Session:
    """The Lua script's `S` for one item (plus the three mpv properties it keeps globally)."""

    def __init__(self, item_id: str, sid: str):
        self.item_id, self.sid = item_id, sid
        self.loaded = self.restarted = self.in_seek = self.eof_reached = False
        self.active = 0.0
        self.media = 0.0
        self.segidx = 0
        self.seg = None            # [index, start, end]
        self.dirty: set[int] = set()
        self.closed: dict[int, list] = {}
        self.pos = self.last_pos = self.last_t = None
        self.dur = None
        self.title = None
        self.raw_title = None
        self.url = ""
        self.start_s = None
        self.network = False
        self.paused = False        # mpv: pause
        self.pfc = False           # mpv: paused-for-cache
        self.speed = 1.0
        self.seek_from = None
        self.w_pos = self.w_paused = self.w_pfc = self.w_speed = self.w_dur = None
        self.last_cp_mono = None
        self.moviebox_meta = None  # seed meta not yet written (written right after `load`)
        self.err = None
        self.done = False

    @property
    def played(self) -> bool:
        return self.restarted


class TvTracker:
    """One player instance (this process) writing one spool file."""

    def __init__(self, spool_dir, *, clock: Clock | None = None, checkpoint_interval: float = 1.0,
                 pid: int | None = None, source: str = "tv", launcher: str = "tv-app"):
        self.spool_dir = Path(spool_dir)
        self.clock = clock or Clock()
        self.interval = max(0.2, float(checkpoint_interval or 1.0))
        self.pid = pid if pid is not None else os.getpid()
        self.source, self.launcher = source, launcher
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}
        self._iid = None
        self._seq = 0
        self._fh = None
        self._path: Path | None = None
        self._bytes = 0
        self._opened_mono = None
        self._pending: list[bytes] = []
        self._wall0 = self._mono0 = None
        self._closed = False
        with _TRACKERS_LOCK:
            _TRACKERS.append(self)

    # ------------------------------------------------------------------ clocks and writer
    def _anchor(self):
        self._wall0, self._mono0 = self.clock.wall(), self.clock.mono()

    def _wall_ms(self, mono: float) -> int:
        if self._wall0 is None or mono - self._mono0 > ANCHOR_REFRESH_S:
            self._anchor()
        return int(math.floor((self._wall0 + (mono - self._mono0)) * 1000 + 0.5))

    @property
    def iid(self) -> str | None:
        return self._iid

    @property
    def spool_path(self) -> Path | None:
        return self._path

    def _ensure_instance(self):
        if self._iid is not None:
            return
        self._anchor()
        wall = self._wall0
        self._iid = "%s-%d-%s" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(wall)), self.pid, secrets.token_hex(4))
        self._path = self.spool_dir / f"{self._iid}.jsonl"
        self._seq = 0
        self._opened_mono = self.clock.mono()
        self._bytes = 0
        ev = {"pid": self.pid, "mpv": "tvtracker/1 (native player)", "src": self.source,
              "launcher": self.launcher, "cfg": clip(str(self.spool_dir.parent), 2000),
              "spool": clip(str(self._path), 2000), "interval": self.interval}
        started = _process_start_ms()
        if started:
            ev["proc_start"] = started
        self._emit("instance", ev)

    def _emit(self, kind: str, fields: dict, mono: float | None = None):
        self._seq += 1
        fields["fmt"], fields["t"], fields["seq"], fields["iid"] = FORMAT, kind, self._seq, self._iid
        clean = {}
        for k, v in fields.items():
            v = finite(v)
            if v is not None:
                clean[k] = v
        mono = self.clock.mono() if mono is None else mono
        clean["w"] = self._wall_ms(mono)
        clean["wa"] = True
        line = (json.dumps(clean, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self._pending.append(line)
        if len(self._pending) > MAX_PENDING:
            del self._pending[0]
        self._flush()

    def _flush(self) -> bool:
        if not self._pending:
            return True
        if self._fh is None:
            try:
                self._fh = open(self._path, "ab")
            except OSError:
                try:
                    self.spool_dir.mkdir(parents=True, exist_ok=True)
                    self._fh = open(self._path, "ab")
                except OSError:
                    log.warning("cannot open spool file %s; keeping events in memory", self._path)
                    return False
        try:
            data = b"".join(self._pending)
            self._fh.write(data)
            self._fh.flush()
        except OSError:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
            return False
        self._bytes += len(data)
        self._pending = []
        return True

    def _close_instance(self):
        if self._iid is None:
            return
        self._emit("bye", {})
        self._flush()
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        self._iid = None
        self._path = None

    # ------------------------------------------------------------------ accounting (the Lua core)
    def _playing(self, s: Session) -> bool:
        return s.loaded and s.restarted and not s.paused and not s.pfc and not s.in_seek and not s.eof_reached

    @staticmethod
    def _mark_dirty(s: Session):
        if s.seg:
            s.dirty.add(s.seg[0])

    def _close_segment(self, s: Session):
        if s.seg:
            self._mark_dirty(s)
            s.closed[s.seg[0]] = list(s.seg)
            s.seg = None

    def _extend_segment(self, s: Session, a, b):
        if not s.seg:
            s.segidx += 1
            s.seg = [s.segidx, a, b]
        else:
            s.seg[2] = b
        self._mark_dirty(s)

    def _rearm(self, s: Session, pos):
        s.last_pos = pos if pos is not None else s.pos
        s.last_t = self.clock.mono()

    @staticmethod
    def _disarm(s: Session):
        s.last_t = None

    def _on_time_pos(self, s: Session, v, strict: bool = False):
        """mpv's time-pos observer. Ticks are 1 s apart (mpv's are per frame), so the plausibility
        window for 'natural playback' has a little more room than the Lua script's 0.25 s."""
        if v is None:
            return
        now = self.clock.mono()
        if self._playing(s) and s.last_t is not None and s.last_pos is not None:
            dt = now - s.last_t
            adv = v - s.last_pos
            if strict and adv <= 0.05:
                # A pause / stall noticed in a tick: the position did not move, so this interval was not
                # playing time (a discrete event would have said when it began).
                s.pos = v
                return
            expected = dt * s.speed
            if 0 <= dt < 5 and -0.05 <= adv <= expected * 1.5 + 0.6:
                s.active += dt
                if adv > 0:
                    s.media += adv
                    self._extend_segment(s, s.last_pos, v)
            else:
                # A jump no seek event explained (stalled decoder, a host-side skip): not natural playback.
                self._close_segment(s)
        s.pos = v
        if self._playing(s):
            s.last_pos = v
            s.last_t = now

    def _segments_payload(self, s: Session) -> list:
        out = []
        for idx in s.dirty:
            seg = s.closed.get(idx)
            if seg is None and s.seg and s.seg[0] == idx:
                seg = list(s.seg)
            if seg:
                out.append([seg[0], finite(seg[1]), finite(seg[2])])
        out.sort(key=lambda x: x[0])
        s.dirty = set()
        s.closed = {}
        return out

    def _checkpoint(self, s: Session, force: bool = False, kind: str | None = None):
        if not s.loaded:
            return
        pos = s.pos
        dirty = bool(s.dirty)
        if (not force and pos == s.w_pos and s.paused == s.w_paused and s.pfc == s.w_pfc
                and s.speed == s.w_speed and s.dur == s.w_dur and not dirty):
            return
        sg = self._segments_payload(s)
        ev = {"sid": s.sid, "pos": pos, "dur": s.dur, "spd": s.speed, "p": s.paused, "pfc": s.pfc,
              "act": s.active, "med": s.media}
        if sg:
            ev["sg"] = sg
        self._emit(kind or "cp", ev)
        s.w_pos, s.w_paused, s.w_pfc, s.w_speed, s.w_dur = pos, s.paused, s.pfc, s.speed, s.dur
        s.last_cp_mono = self.clock.mono()

    # ------------------------------------------------------------------ session lifecycle
    def start_session(self, item_id: str, *, url: str, title: str | None = None, identity=None,
                      moviebox: dict | None = None, meta: dict | None = None, source: str | None = None,
                      launcher: str | None = None, start_s: float | None = None) -> Session:
        """mpv's start-file: opens a session for one item and writes its `start` line.

        identity   anime-sh's watchtracker-identity token (base64url JSON) or the decoded dict.
        moviebox   {provider, subject_id, season, episode}: the moviebox-* script-opts.
        meta       {title, stype, release_year}: the seed state MovieBox writes; written after `load`.
        start_s    where playback was asked to begin: `play` is written at `opened` with this position when
                   the player gives none (None: `play` waits for the first tick that has a position).
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("the tracker is closed")
            if item_id in self._sessions and not self._sessions[item_id].done:
                self._finish(self._sessions[item_id], "replaced")
            self._maybe_rotate()
            self._ensure_instance()
            s = Session(item_id, f"{self._iid}-{secrets.token_hex(3)}")
            self._sessions[item_id] = s
            ident, ident_raw = _decode_identity(identity)
            mb = None
            if moviebox:
                mb = {"src": "moviebox", "provider": str(moviebox.get("provider") or ""),
                      "subject_id": str(moviebox.get("subject_id") or ""),
                      "season": int(moviebox.get("season") or 0), "episode": int(moviebox.get("episode") or 0)}
                s.moviebox_meta = meta
            if mb:
                src = lch = "moviebox"
            elif ident and isinstance(ident.get("src"), str):
                src = lch = ident["src"]
            else:
                src, lch = source or self.source, launcher or self.launcher
            locator, stripped = sanitize_locator(url)
            s.network = _is_network(url)
            ev = {"sid": s.sid, "src": src, "launcher": lch, "path": clip(locator, 4000), "stripped": stripped,
                  "playlist_pos": 0, "playlist_count": 1, "wd": clip(_cwd(), 4000)}
            if mb:
                ev["ident"] = mb
            if ident:
                ev["ident"] = ident
            if ident_raw:
                ev["ident_raw"] = ident_raw
            self._emit("start", ev)
            s.raw_title = title
            s.url = url
            s.start_s = _number(start_s)
            return s

    def session(self, item_id: str) -> Session | None:
        return self._sessions.get(item_id)

    def active_sessions(self) -> int:
        with self._lock:
            return sum(1 for s in self._sessions.values() if not s.done)

    def _maybe_rotate(self):
        """Between items: a long-lived process starts a new instance now and then, so that finished
        spool files can be ingested to the end and archived (the ingester archives closed instances)."""
        if self._iid is None or any(not x.done for x in self._sessions.values()):
            return
        age = self.clock.mono() - (self._opened_mono or 0)
        if age > ROTATE_AFTER_S or self._bytes > ROTATE_AFTER_BYTES:
            self._sessions = {}
            self._close_instance()

    def _finish(self, s: Session, reason: str, err=None):
        """end-file: close the segment, last checkpoint, `end`."""
        if s.done:
            return
        self._close_segment(s)
        self._disarm(s)
        if s.loaded:
            self._checkpoint(s, True)
        self._emit("end", {"sid": s.sid, "reason": reason, "err": clip(str(err), 300) if err else None,
                           "pos": s.pos, "dur": s.dur, "loaded": s.loaded})
        s.done = True

    def close(self, reason: str = "quit"):
        """Process shutdown: every open item ends with `quit`, then `bye` (the Lua `shutdown` event)."""
        with self._lock:
            for s in list(self._sessions.values()):
                if not s.done:
                    self._close_segment(s)
                    if s.loaded:
                        self._checkpoint(s, True)
                    self._emit("end", {"sid": s.sid, "reason": reason, "pos": s.pos, "dur": s.dur,
                                       "loaded": s.loaded})
                    s.done = True
            self._close_instance()
            self._closed = True
        with _TRACKERS_LOCK:
            if self in _TRACKERS:
                _TRACKERS.remove(self)

    # ------------------------------------------------------------------ C1 events
    def handle_event(self, ev: dict):
        """One C1 event from the player (any thread)."""
        kind, item = ev.get("ev"), ev.get("item_id")
        with self._lock:
            s = self._sessions.get(item)
            if s is None or s.done:
                return
            fn = getattr(self, f"_on_{kind}", None)
            if fn is not None:
                fn(s, ev)

    def _sync_flags(self, s: Session, ev: dict):
        """State carried by a tick that the discrete events (pause / resume / speed) may have missed."""
        pos = _number(ev.get("position_s"))
        sp = _number(ev.get("speed"))
        if "paused" in ev and bool(ev["paused"]) != s.paused:
            if ev["paused"]:
                self._pause(s, pos, strict=True)
            else:
                self._resume(s, pos)
        if "buffering" in ev and bool(ev["buffering"]) != s.pfc:
            self._buffering(s, bool(ev["buffering"]), pos, strict=True)
        if sp is not None and sp > 0 and sp != s.speed:
            self._speed(s, sp, pos)

    def _set_duration(self, s: Session, d):
        d = _number(d)
        if d is not None and d > 0:
            s.dur = float(d)

    def _on_opened(self, s: Session, ev: dict):
        """file-loaded: the `load` line, then MovieBox's seed meta."""
        if s.loaded:
            return
        s.loaded = True
        self._set_duration(s, ev.get("duration_s"))
        s.title = _safe_name(s.raw_title, s.network) if s.raw_title else None
        tags, vw, vh = {}, None, None
        for t in _track_list(ev.get("tracks")):
            if t.get("type") in (None, "video", "VIDEO", 2) and vw is None and t.get("width"):
                vw, vh = _number(t.get("width")), _number(t.get("height"))
        url_name = ev.get("filename") or _basename(s.url)
        self._emit("load", {"sid": s.sid, "dur": s.dur, "title": clip(s.title, 1000),
                            "filename": clip(_safe_name(url_name, s.network), 1000) if url_name else None,
                            "size": None, "fmt_name": clip(ev.get("format"), 100) if ev.get("format") else None,
                            "seekable": s.dur is not None, "net": s.network, "vw": vw, "vh": vh, "tags": tags})
        if s.moviebox_meta:
            m = s.moviebox_meta
            if isinstance(m.get("title"), str) and m["title"]:
                self._emit("meta", {"sid": s.sid, "src": "moviebox", "title": clip(m["title"], 500),
                                    "stype": _number(m.get("stype")),
                                    "release_year": clip(str(m.get("release_year") or ""), 16)})
            s.moviebox_meta = None
        pos = _number(ev.get("position_s"))
        if pos is None:
            pos = s.start_s
        if pos is not None:
            self._restart(s, pos)

    def _restart(self, s: Session, pos):
        """playback-restart: the first one is `play`; later ones complete a seek."""
        first = not s.restarted
        s.restarted = True
        s.in_seek = False
        s.eof_reached = False
        self._rearm(s, pos)
        s.pos = pos if pos is not None else s.pos
        if not first and s.seek_from is not None:
            self._emit("seek", {"sid": s.sid, "from": s.seek_from, "to": pos})
            self._checkpoint(s, True)
        elif first:
            self._emit("play", {"sid": s.sid, "pos": pos})
            self._checkpoint(s, True)
        s.seek_from = None

    def _on_tick(self, s: Session, ev: dict):
        pos = _number(ev.get("position_s"))
        if not s.loaded:                      # the `opened` event was lost: a tick proves the file is loaded
            self._on_opened(s, ev)
        self._set_duration(s, ev.get("duration_s"))
        if not s.restarted:
            if "paused" in ev:
                s.paused = bool(ev["paused"])
            if "buffering" in ev:
                s.pfc = bool(ev["buffering"])
            sp = _number(ev.get("speed"))
            if sp is not None and sp > 0:
                s.speed = float(sp)
            if pos is not None:
                self._restart(s, pos)
            return
        self._sync_flags(s, ev)
        self._on_time_pos(s, pos)
        now = self.clock.mono()
        if s.last_cp_mono is None or now - s.last_cp_mono >= self.interval * 0.9:
            self._checkpoint(s, False)

    def _pause(self, s: Session, pos, strict: bool = False):
        if s.paused:
            return
        if pos is not None and s.restarted:
            self._on_time_pos(s, pos, strict)
        s.paused = True
        if not s.loaded:
            return
        self._disarm(s)
        self._emit("pause", {"sid": s.sid, "pos": s.pos})
        self._checkpoint(s, True)

    def _resume(self, s: Session, pos):
        if not s.paused:
            return
        s.paused = False
        if not s.loaded:
            return
        if pos is not None:
            s.pos = pos
        self._rearm(s, pos)
        self._emit("unpause", {"sid": s.sid, "pos": s.pos})
        self._checkpoint(s, True)

    def _buffering(self, s: Session, on: bool, pos, strict: bool = False):
        if s.pfc == on:
            return
        if on and pos is not None and s.restarted:
            self._on_time_pos(s, pos, strict)
        s.pfc = on
        if not s.loaded:
            return
        if on:
            self._disarm(s)
        else:
            self._rearm(s, pos)
        self._emit("stall" if on else "unstall", {"sid": s.sid, "pos": s.pos})

    def _speed(self, s: Session, v, pos):
        if v is None or v <= 0:
            return
        old = s.speed
        if old == v:
            return
        if pos is not None and s.restarted:
            self._on_time_pos(s, pos)          # up to here at the old speed
        s.speed = float(v)
        if s.loaded:
            self._emit("speed", {"sid": s.sid, "from": old, "to": s.speed, "pos": s.pos})
            self._checkpoint(s, True)

    def _on_pause(self, s: Session, ev: dict):
        self._pause(s, _number(ev.get("position_s")))

    def _on_resume(self, s: Session, ev: dict):
        self._resume(s, _number(ev.get("position_s")))

    def _on_speed(self, s: Session, ev: dict):
        self._speed(s, _number(ev.get("speed")), _number(ev.get("position_s")))

    def _on_buffering(self, s: Session, ev: dict):          # not in C1; accepted if the player sends it
        self._buffering(s, bool(ev.get("buffering", True)), _number(ev.get("position_s")))

    def _on_seek(self, s: Session, ev: dict):
        """mpv's `seek` event, then (a moment later) `playback-restart`: one step here, the jump is known."""
        frm, to = _number(ev.get("from_s")), _number(ev.get("to_s"))
        if not s.loaded:
            return
        if s.restarted and not s.in_seek:
            if frm is not None:
                self._on_time_pos(s, frm)
            s.seek_from = s.pos
        self._close_segment(s)
        s.in_seek = True
        self._disarm(s)
        self._restart(s, to)

    def _on_ended(self, s: Session, ev: dict):
        """eof-reached, then end-file (reason eof) right behind it, as mpv does with keep-open=no."""
        if not s.loaded or s.eof_reached:
            return
        self._set_duration(s, ev.get("duration_s"))
        pos = _number(ev.get("position_s"))
        if pos is not None and s.restarted:
            self._on_time_pos(s, pos)
        s.eof_reached = True
        self._close_segment(s)
        self._disarm(s)
        self._emit("eofr", {"sid": s.sid, "pos": s.pos, "dur": s.dur})
        self._checkpoint(s, True)
        self._finish(s, "eof")

    def _on_error(self, s: Session, ev: dict):
        msg = ev.get("message") or ev.get("code") or "error"
        s.err = str(msg)
        if not s.loaded:
            self._finish(s, "error", s.err)       # could not open: start + end(loaded=false), as mpv writes
        # an error during playback is followed by `closed` (reason error), which ends the session

    def _on_closed(self, s: Session, ev: dict):
        reason = ev.get("reason") or "quit"
        pos = _number(ev.get("position_s"))
        self._set_duration(s, ev.get("duration_s"))
        if pos is not None and s.restarted:
            if self._playing(s):
                self._on_time_pos(s, pos)
            else:
                s.pos = pos
        self._finish(s, reason, s.err if reason == "error" else None)


def _track_list(tracks):
    if isinstance(tracks, dict):
        tracks = tracks.get("video") or tracks.get("tracks") or []
        if isinstance(tracks, dict):
            tracks = [tracks]
    return [t for t in (tracks if isinstance(tracks, list) else []) if isinstance(t, dict)]


def _basename(url: str):
    """mpv's `filename` of a URL: the last path component."""
    path = re.sub(r"[?#].*$", "", url or "", flags=re.S)
    path = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/]*", "", path)
    return path.rstrip("/").rsplit("/", 1)[-1] or None


def _cwd() -> str:
    try:
        return os.getcwd()
    except OSError:
        return ""


def _process_start_ms() -> int | None:
    """When this process started, if winproc can tell on this platform (it may not: then None)."""
    try:
        from . import winproc
        info = winproc.process_info(os.getpid())
        ms = getattr(info, "create_ms", None)
        if isinstance(ms, (int, float)) and 0 < ms <= time.time() * 1000 + 1000:
            return int(ms)
    except Exception:  # noqa: BLE001 - a nicety, never a reason to fail
        pass
    return None
