"""The TV's native player, seen from Python (contract C1 in docs\\TV.md).

On the desktop a Play starts mpv. On the TV the website's Python (Chaquopy) asks a
native ExoPlayer screen to play a stream and gets its events back; each opened
item is tracked by `watchtracker.tvtracker`, which writes the same spool lines
as `watchtracker.lua`. Nothing here is imported on Windows unless a player host
is configured (tests inject `FakePlayerHost`; on Android WATCHWEB_PLATFORM=android-tv
makes the WebApp create `AndroidPlayerHost`), and `java` is only imported when
the Android host actually talks to Kotlin.

  host.open(req, tracking=None) -> PlayerHandle      one screen: a new open() closes the old item ("replaced")
  PlayerHandle                                       alive / events() / seek() / stop() (+ wait_closed, exit_code ...)
  on_player_event(json_str)                          called from Kotlin on ITS thread: thread-safe, hands the
                                                     event to the asyncio loop (call_soon_threadsafe)
  TvAnimePlayer                                      anime-sh's Player protocol on top of a host
  FakePlayerHost                                     a simulated player for tests (real or scaled time)

`tracking` stays on the Python side (Kotlin never sees it):
  {"identity": <anime-sh watchtracker-identity token or dict>,
   "moviebox": {"provider", "subject_id", "season", "episode"}, "meta": {"title", "stype", "release_year"}}

Events not in the C1 table that this side tolerates (all optional): `opened.position_s` (the position at
which playback began; without it `play` is written with the first tick), `opened.tracks`, `opened.filename`.
After `ended` the player screen should close itself (a `closed` is expected within a few seconds; if it
does not come, this side closes the item locally).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import threading
import time
import uuid
from dataclasses import dataclass

from watchtracker.tvtracker import Clock, ScaledClock, TvTracker, default_spool_dir

log = logging.getLogger("watchweb.tvplayer")

ENDED_GRACE_S = 3.0        # after `ended` / `error`: how long the screen has to report `closed` before we do
STOP_GRACE_S = 5.0         # after stop(): the same
_REG_LOCK = threading.Lock()
_HANDLES: dict[str, "PlayerHandle"] = {}
# () -> None, any thread: the viewer left the screen while it waited for another source or the next episode (set by the app).
on_giveup = None


# ---------------------------------------------------------------------------- event entry point

def on_player_event(json_str: str) -> None:
    """Kotlin -> Python (any thread). Unknown or finished items are ignored."""
    try:
        ev = json.loads(json_str)
    except (TypeError, ValueError):
        log.warning("unreadable player event: %r", str(json_str)[:200])
        return
    if not isinstance(ev, dict):
        return
    if ev.get("ev") == "giveup":             # about the search for the next item, which has no handle yet
        if on_giveup is not None:
            on_giveup()
        return
    with _REG_LOCK:
        h = _HANDLES.get(ev.get("item_id"))
    if h is None:
        log.debug("event %s for unknown item %s", ev.get("ev"), ev.get("item_id"))
        return
    h._post(ev)


# ---------------------------------------------------------------------------- handle

class PlayerHandle:
    """One opened item. `events()` yields every C1 event in order, ending with `closed`."""

    def __init__(self, host: "BasePlayerHost", req: dict, loop, session, since_ms: int):
        self.host, self.req, self.loop, self._session = host, req, loop, session
        self.item_id: str = req["item_id"]
        self.alive = True
        self.since_ms = since_ms           # in the tracker's clock: sessions of this item start at or after it
        self.opened = False
        self.ended = False
        self.error: dict | None = None
        self.position_s: float | None = req.get("start_s") or 0.0
        self.duration_s: float | None = None
        self.paused = False
        self.buffering = False
        self.close_reason: str | None = None
        self._q: asyncio.Queue = asyncio.Queue()
        self._closed = asyncio.Event()
        self._drop = False
        self._timer = None
        self.relinked_at: float | None = None      # the position at the last renewal
        self.relinker = None               # async () -> {"url", "headers"} or None: a fresh address for this very item
        self.missing_since: float | None = None     # host.reap(): when the screen first said it no longer has it

    # -- state the callers read
    @property
    def played(self) -> bool:
        """True once playback really started (the tracker wrote `play`)."""
        return bool(self._session is not None and self._session.restarted)

    @property
    def exit_code(self) -> int:
        """mpv-style code for the jobs monitor: 0 closed, 2 never opened / never played, 3 failed while playing."""
        if self.error is not None or self.close_reason == "error":
            return 3 if self.played else 2
        return 0

    # -- commands (thread-safe)
    def seek(self, seconds: float) -> None:
        if self.alive:
            self.host._native_seek(self.item_id, float(seconds))

    def stop(self) -> None:
        """Like closing mpv: the item ends with reason "quit"."""
        if not self.alive:
            return
        if self.ended:                       # played out already: nothing left to close, the grace timer finishes it
            return
        self.host._native_stop(self.item_id)
        self._arm_timer(STOP_GRACE_S, "quit")

    def offer_next(self, label: str = "") -> None:
        """Another episode follows: the screen shows its Next button and the "Up next" card at the end."""
        if self.alive:
            self.host._native_offer_next(self.item_id, label)

    def dismiss(self) -> None:
        """The next episode the screen is waiting for does not come: close it."""
        self.host._native_stop(self.item_id)

    async def _relink(self) -> None:
        """The stream's address stopped working while it played: the owner finds a new one, the screen goes on."""
        fresh = None
        try:
            if self.relinker is not None:
                fresh = await self.relinker()
        except Exception as e:  # noqa: BLE001 - the screen then offers Try again / Close
            log.info("no fresh address for item %s: %s", self.item_id, e)
        if self.alive:
            self.host._native_relink({"item_id": self.item_id, **(fresh or {"failed": True})})

    def discard_events(self) -> None:
        """Nobody will iterate events(): do not queue them (MovieBox jobs only watch the state)."""
        self._drop = True
        while not self._q.empty():
            self._q.get_nowait()

    async def events(self):
        while True:
            ev = await self._q.get()
            if ev is None:
                return
            yield ev

    async def wait_closed(self, timeout: float | None = None) -> bool:
        try:
            await asyncio.wait_for(self._closed.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    # -- delivery (from on_player_event: any thread)
    def _post(self, ev: dict) -> None:
        loop = self.loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                loop.call_soon_threadsafe(self._deliver, ev)
                return
        self._deliver(ev)

    def _arm_timer(self, seconds: float, reason: str) -> None:
        loop = self.loop
        if loop is None or not loop.is_running():
            return
        if self._timer is not None:
            self._timer.cancel()
        self._timer = loop.call_later(seconds, self._force_close, reason)

    def _force_close(self, reason: str) -> None:
        if self.alive:
            self._deliver({"ev": "closed", "item_id": self.item_id, "reason": reason,
                           "position_s": self.position_s, "duration_s": self.duration_s, "synthetic": True})

    def _deliver(self, ev: dict) -> None:
        kind = ev.get("ev")
        if not self.alive:
            return
        if kind == "relink":                 # nothing about what is watched: not for the tracker
            if isinstance(ev.get("position_s"), (int, float)):
                self.position_s = float(ev["position_s"])
            self._relink_task = asyncio.ensure_future(self._relink())
            return
        try:
            self.host.tracker.handle_event(ev)
        except Exception:  # noqa: BLE001 - tracking must never break playback
            log.exception("tracker failed on %s", kind)
        for key, attr in (("position_s", "position_s"), ("duration_s", "duration_s")):
            v = ev.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                if key == "duration_s" and v <= 0:
                    continue
                setattr(self, attr, float(v))
        if kind == "opened":
            self.opened = True
        elif kind == "tick":
            self.paused, self.buffering = bool(ev.get("paused")), bool(ev.get("buffering"))
            bps = ev.get("net_bps")
            if isinstance(bps, (int, float)) and not isinstance(bps, bool):
                from . import moviebox          # what the line carried: the next choice of version fits it
                moviebox.note_line_speed(bps)
        elif kind == "ended":
            self.ended = True
            self._arm_timer(ENDED_GRACE_S, "quit")
        elif kind == "error":
            self.error = ev
            self._arm_timer(ENDED_GRACE_S, "error")
        if not self._drop:
            self._q.put_nowait(ev)
        if kind == "closed":
            self.alive = False
            self.close_reason = ev.get("reason") or "quit"
            if self._timer is not None:
                self._timer.cancel()
            self.host._forget(self)
            self._closed.set()
            if not self._drop:
                self._q.put_nowait(None)


class HandleProc:
    """What jobs.Jobs watches for a player-screen job instead of an mpv process (poll() like a Popen)."""

    is_player = True

    def __init__(self, handle: PlayerHandle):
        self.handle = handle
        self.pid = os.getpid()               # the tracker's instance is this process (player_instance.pid)
        self.since_ms = handle.since_ms

    def poll(self):
        return None if self.handle.alive else self.handle.exit_code

    def stop(self) -> None:
        self.handle.stop()


# ---------------------------------------------------------------------------- hosts

class BasePlayerHost:
    """Single screen; a tracker session per item."""

    name = "base"

    def __init__(self, *, spool_dir=None, clock: Clock | None = None):
        self.spool_dir = spool_dir
        self.clock = clock or Clock()
        self._tracker: TvTracker | None = None
        self._lock = threading.RLock()
        self._current: PlayerHandle | None = None
        self._last_id: str | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    def bind(self, paths) -> None:
        """Called by the WebApp: where the spool goes (WATCHTRACKER_SPOOL_DIR wins, as for mpv)."""
        if self.spool_dir is None:
            self.spool_dir = default_spool_dir(paths)

    @property
    def tracker(self) -> TvTracker:
        with self._lock:
            if self._tracker is None:
                self._tracker = TvTracker(self.spool_dir or default_spool_dir(), clock=self.clock)
            return self._tracker

    def open(self, req: dict, tracking: dict | None = None) -> PlayerHandle:
        req = dict(req)
        req.setdefault("item_id", uuid.uuid4().hex)
        req.setdefault("headers", {})
        req.setdefault("subtitles", [])
        req.setdefault("start_s", 0.0)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self.loop
        tracking = tracking or {}
        with self._lock:
            prev = self._current
            if prev is not None and prev.alive:
                prev._force_close("replaced")       # single screen: the old item ends first
            since_ms = int(self.clock.wall() * 1000) - 20     # jobs find this item's session by pid + time
            session = self.tracker.start_session(
                req["item_id"], url=req.get("url") or "", title=req.get("title"),
                identity=tracking.get("identity"), moviebox=tracking.get("moviebox"), meta=tracking.get("meta"),
                start_s=req.get("start_s"))
            handle = PlayerHandle(self, req, loop, session, since_ms)
            with _REG_LOCK:
                _HANDLES[handle.item_id] = handle
            self._current, self._last_id = handle, handle.item_id
        try:
            self._native_open(req)
        except Exception as e:  # noqa: BLE001 - the item fails like an mpv that could not start
            log.warning("the player could not be opened: %s", e)
            handle._deliver({"ev": "error", "item_id": handle.item_id, "code": "native_open", "message": str(e),
                             "position_s": 0})
            handle._deliver({"ev": "closed", "item_id": handle.item_id, "reason": "error", "position_s": 0})
        return handle

    def _forget(self, handle: PlayerHandle) -> None:
        with _REG_LOCK:
            if _HANDLES.get(handle.item_id) is handle:
                del _HANDLES[handle.item_id]
        with self._lock:
            if self._current is handle:
                self._current = None

    def nothing_follows(self) -> None:
        """The screen waits for another source after one that did not open, and none does: close it."""
        if self._last_id is not None and self._current is None:
            try:
                self._native_stop(self._last_id)
            except Exception as e:  # noqa: BLE001
                log.debug("nothing_follows: %s", e)

    @property
    def current(self) -> PlayerHandle | None:
        return self._current

    def reap(self) -> None:
        """An item the screen no longer holds (it was closed by Android without telling us) ends now, so it
        does not stay "Now playing". Asked twice, 15 s apart, before it counts: an item being replaced or a
        screen being re-created answers "no" for a moment."""
        cur = self._current
        if cur is None or not cur.alive or not cur.opened:
            return
        try:
            gone = not self._native_is_open(cur.item_id)
        except Exception:  # noqa: BLE001 - an older app cannot say: assume it is open
            gone = False
        now = time.monotonic()
        if not gone:
            cur.missing_since = None
        elif cur.missing_since is None:
            cur.missing_since = now
        elif now - cur.missing_since >= 15:
            log.info("item %s is no longer on the screen; closing it", cur.item_id)
            cur._post({"ev": "closed", "item_id": cur.item_id, "reason": "quit", "position_s": cur.position_s,
                       "duration_s": cur.duration_s, "synthetic": True})

    def _native_is_open(self, item_id: str) -> bool:
        return True

    async def aclose(self) -> None:
        """The app is shutting down: every open item ends with `quit`, then the instance says `bye`."""
        with self._lock:
            cur = self._current
        if cur is not None and cur.alive:
            try:
                self._native_stop(cur.item_id)
            except Exception:  # noqa: BLE001
                pass
        if self._tracker is not None:
            self._tracker.close()
        with _REG_LOCK:
            for k in [k for k, h in _HANDLES.items() if h.host is self]:
                _HANDLES.pop(k, None)

    # -- the native side
    def _native_open(self, req: dict) -> None:
        raise NotImplementedError

    def _native_seek(self, item_id: str, seconds: float) -> None:
        raise NotImplementedError

    def _native_stop(self, item_id: str) -> None:
        raise NotImplementedError

    def _native_offer_next(self, item_id: str, label: str) -> None:
        raise NotImplementedError

    def _native_relink(self, answer: dict) -> None:
        raise NotImplementedError


class AndroidPlayerHost(BasePlayerHost):
    """com.watchtracker.tv.PlayerBridge (Kotlin) over Chaquopy. `java` is imported on first use only."""

    name = "android"
    CLASS = "com.watchtracker.tv.PlayerBridge"

    def _bridge(self):
        from java import jclass          # Chaquopy only; never imported on Windows
        return jclass(self.CLASS)

    def _native_open(self, req: dict) -> None:
        self._bridge().open(json.dumps(req, ensure_ascii=False))

    def _native_seek(self, item_id: str, seconds: float) -> None:
        self._bridge().seek(item_id, float(seconds))

    def _native_stop(self, item_id: str) -> None:
        self._bridge().stop(item_id)

    def _native_offer_next(self, item_id: str, label: str) -> None:
        self._bridge().offerNext(item_id, label)

    def _native_relink(self, answer: dict) -> None:
        self._bridge().relink(json.dumps(answer, ensure_ascii=False))

    def _native_is_open(self, item_id: str) -> bool:
        return bool(self._bridge().isOpen(item_id))

    def sign_in(self, out: str) -> None:
        """YouTube's sign-in page on the phone; the answer appears in the file `out`."""
        self._bridge().signIn(out)

    def downloads_active(self, items: list) -> None:
        """What is being downloaded now: the app keeps running for it and shows it (DownloadService)."""
        self._bridge().downloads(json.dumps(items, ensure_ascii=False))


class WebPlayerHost(BasePlayerHost):
    """The page itself as the screen: YouTube's embedded player when our own players cannot open a video.

    The page learns what to open from the job (`job.embed`), sends the C1 events itself (`event()`), and gets this
    side's commands (stop, seek) back in the answer to each one. A page that stops talking (closed tab, sleeping
    phone) counts as closed: `reap()` asks `_native_is_open`, which is "heard from in the last SILENT_S"."""

    name = "web"
    SILENT_S = 20.0

    def __init__(self, **kw):
        super().__init__(**kw)
        self._cmds: dict[str, list] = {}
        self._seen: dict[str, float] = {}

    def event(self, ev: dict) -> dict:
        """One event from the page; the answer carries what the page should do now."""
        item = ev.get("item_id")
        with self._lock:
            known = item in self._cmds
            if known:
                self._seen[item] = time.monotonic()
                cmds, self._cmds[item] = self._cmds[item], []
        if not known:
            return {"alive": False, "cmds": [{"cmd": "stop"}]}
        on_player_event(json.dumps(ev))
        return {"alive": True, "cmds": cmds}

    def _queue(self, item_id: str, cmd: dict) -> None:
        with self._lock:
            if item_id in self._cmds:
                self._cmds[item_id].append(cmd)

    def _forget(self, handle: PlayerHandle) -> None:
        super()._forget(handle)
        with self._lock:
            self._cmds.pop(handle.item_id, None)
            self._seen.pop(handle.item_id, None)

    def _native_open(self, req: dict) -> None:
        with self._lock:
            self._cmds[req["item_id"]] = []
            self._seen[req["item_id"]] = time.monotonic()

    def _native_seek(self, item_id: str, seconds: float) -> None:
        self._queue(item_id, {"cmd": "seek", "s": seconds})

    def _native_stop(self, item_id: str) -> None:
        self._queue(item_id, {"cmd": "stop"})

    def _native_offer_next(self, item_id: str, label: str) -> None:
        self._queue(item_id, {"cmd": "next", "label": label})

    def _native_relink(self, answer: dict) -> None:
        pass

    def _native_is_open(self, item_id: str) -> bool:
        with self._lock:
            seen = self._seen.get(item_id)
        return seen is not None and time.monotonic() - seen < self.SILENT_S

    def reap(self) -> None:
        """Like the base, but an item the page never opened ends too (the page went away before it began)."""
        cur = self._current
        if cur is not None and cur.alive and not cur.opened and not self._native_is_open(cur.item_id):
            cur._post({"ev": "closed", "item_id": cur.item_id, "reason": "quit", "position_s": cur.position_s,
                       "synthetic": True})
            return
        super().reap()


# ---------------------------------------------------------------------------- fake player (tests)

class FakePlayer:
    """A simulated player screen: plays in (scaled) real time and talks C1 through on_player_event, from
    its own thread, exactly as Kotlin would. Tests script it (`host.scripts`) or let it play to the end.

    Script primitives (call them from the script, which runs on the player thread):
      play(s)  pause()  resume()  seek(to)  speed(x)  buffer(on)  stall(s)  quit()  crash()  fail(message)
    """

    TICK_S = 1.0

    def __init__(self, host: "FakePlayerHost", req: dict, script=None):
        self.host, self.req, self.script = host, req, script
        self.item_id = req["item_id"]
        self.clock = host.clock
        self.duration = float(host.duration_for(req))
        self.pos = float(req.get("start_s") or 0.0)
        self.paused = self.buffering = False
        self.rate = 1.0
        self.finished = False
        self.crashed = False
        self._cmds: queue.Queue = queue.Queue()
        self._last_tick = None
        self._last = None
        self.thread = threading.Thread(target=self._main, name=f"fake-player-{self.item_id[:6]}", daemon=True)

    def start(self):
        self.thread.start()

    # -- event plumbing
    def _emit(self, ev: str, **kw):
        kw.update(ev=ev, item_id=self.item_id)
        on_player_event(json.dumps(kw))

    def _tick(self):
        self._last_tick = self.clock.mono()
        self._emit("tick", position_s=round(self.pos, 3), duration_s=self.duration, paused=self.paused,
                   buffering=self.buffering, speed=self.rate)

    def _closed(self, reason: str):
        self.finished = True
        self._emit("closed", reason=reason, position_s=round(self.pos, 3), duration_s=self.duration)

    # -- commands from Python (host.seek / host.stop), run on this thread
    def command(self, *cmd):
        self._cmds.put(cmd)

    def _drain(self):
        while not self.finished:
            try:
                cmd = self._cmds.get_nowait()
            except queue.Empty:
                return
            if cmd[0] == "seek":
                self.seek(cmd[1])
            elif cmd[0] == "stop":
                self.quit()

    # -- script primitives
    def play(self, seconds: float) -> bool:
        """Let (virtual) time pass; False when the item is over (ended, closed, crashed)."""
        end = self.clock.mono() + seconds
        if self._last is None:
            self._last = self.clock.mono()
        while not self.finished:
            self._drain()
            if self.finished:
                break
            now = self.clock.mono()
            dt, self._last = now - self._last, now
            if not self.paused and not self.buffering:
                self.pos = min(self.duration, self.pos + dt * self.rate)
            if self.pos >= self.duration:
                self._tick()
                self.finished = True
                self._emit("ended", position_s=round(self.pos, 3), duration_s=self.duration)
                if self.host.close_on_end:          # the screen closes itself, as the contract expects
                    self._emit("closed", reason="quit", position_s=round(self.pos, 3), duration_s=self.duration)
                return False
            if self._last_tick is None or now - self._last_tick >= self.TICK_S:
                self._tick()
            if now >= end:
                return True
            time.sleep(0.01)
        return False

    def pause(self):
        if not self.paused:
            self.paused = True
            self._emit("pause", position_s=round(self.pos, 3))

    def resume(self):
        if self.paused:
            self.paused = False
            self._emit("resume", position_s=round(self.pos, 3))

    def seek(self, to: float):
        frm, self.pos = self.pos, max(0.0, min(float(to), self.duration))
        self._emit("seek", from_s=round(frm, 3), to_s=round(self.pos, 3))

    def speed(self, x: float):
        self.rate = float(x)
        self._emit("speed", speed=self.rate)

    def buffer(self, on: bool):
        self.buffering = bool(on)

    def stall(self, seconds: float):
        self.buffer(True)
        self.play(seconds)
        self.buffer(False)

    def quit(self):
        if not self.finished:
            self._closed("quit")

    def crash(self):
        """The app dies: nothing more is said."""
        self.finished = self.crashed = True

    def fail(self, message: str = "playback failed"):
        self._emit("error", code="playback", message=message, position_s=round(self.pos, 3))
        self._closed("error")

    # -- thread body
    def _main(self):
        try:
            err = self.host.take_open_failure(self.req)
            if self.host.open_delay:
                time.sleep(self.host.open_delay)
            self._drain()
            if self.finished:
                return
            if err:
                self._emit("error", code=self.host.failure_code, message=err, position_s=0)
                self._closed("error")
                return
            opened = {"duration_s": self.duration, "tracks": [{"type": "video", "width": 1280, "height": 720}]}
            if self.host.opened_position:
                opened["position_s"] = self.pos
            self._emit("opened", **opened)
            if self.host.first_tick_s:
                self._last = self.clock.mono()
                self.play(self.host.first_tick_s)
            else:
                self._tick()
            if self.script is not None:
                self.script(self)
            self.play(float("inf"))
        except Exception:  # noqa: BLE001 - a broken script must not hang the test run silently
            log.exception("fake player script failed")
            if not self.finished:
                self._closed("error")


class FakePlayerHost(BasePlayerHost):
    """A PlayerHost for tests: no Android, no mpv. Every open() starts a FakePlayer thread.

      FakePlayerHost(duration=60.0 | {url-substring: seconds} | callable(req), time_scale=1.0,
                     open_delay=0.0, first_tick_s=0.0, opened_position=False, close_on_end=True,
                     spool_dir=None)
      host.scripts            FIFO list of script(player) for the next open()s (None = play to the end)
      host.fail_next(msg)     the next open() fails with an `error` before `opened`
      host.requests           every req received; host.players the FakePlayer of each
    """

    name = "fake"

    def __init__(self, *, duration=60.0, time_scale: float = 1.0, open_delay: float = 0.0, first_tick_s: float = 0.0,
                 opened_position: bool = False, close_on_end: bool = True, spool_dir=None):
        super().__init__(spool_dir=spool_dir, clock=ScaledClock(time_scale) if time_scale != 1.0 else Clock())
        self.close_on_end = close_on_end
        self.duration = duration
        self.open_delay = open_delay
        self.first_tick_s = first_tick_s
        self.opened_position = opened_position
        self.scripts: list = []
        self.failures: list[str] = []
        self.failure_code = "open"
        self.requests: list[dict] = []
        self.players: list[FakePlayer] = []
        self.native_open_error: str | None = None
        self.relinks: list[dict] = []
        self.offered: list[tuple[str, str]] = []

    def duration_for(self, req: dict) -> float:
        d = self.duration
        if callable(d):
            return float(d(req))
        if isinstance(d, dict):
            for needle, secs in d.items():
                if needle in (req.get("url") or ""):
                    return float(secs)
            return 60.0
        return float(d)

    def fail_next(self, message: str = "could not open the stream", code: str = "open") -> None:
        self.failures.append(message)
        self.failure_code = code

    def take_open_failure(self, req: dict):
        return self.failures.pop(0) if self.failures else None

    def player_for(self, item_id: str) -> FakePlayer | None:
        return next((p for p in self.players if p.item_id == item_id), None)

    def _native_open(self, req: dict) -> None:
        if self.native_open_error:
            raise RuntimeError(self.native_open_error)
        for old in self.players:                 # one screen: the old item's player goes away
            if not old.finished:
                old.command("stop")
        self.requests.append(req)
        script = self.scripts.pop(0) if self.scripts else None
        p = FakePlayer(self, req, script)
        self.players.append(p)
        p.start()

    def _native_seek(self, item_id: str, seconds: float) -> None:
        p = self.player_for(item_id)
        if p is not None:
            p.command("seek", seconds)

    def _native_stop(self, item_id: str) -> None:
        p = self.player_for(item_id)
        if p is not None:
            p.command("stop")

    def _native_offer_next(self, item_id: str, label: str) -> None:
        self.offered.append((item_id, label))

    def _native_relink(self, answer: dict) -> None:
        self.relinks.append(answer)


# ---------------------------------------------------------------------------- anime-sh's Player protocol

@dataclass
class TvPlayerEvent:
    """anime-sh's MpvEvent (position_s / duration_s are whole seconds, eof ends the walk)."""
    position_s: int
    duration_s: int
    paused: bool
    eof: bool
    reason: str | None = None


_REASON = {"quit": "quit", "replaced": "stop", "error": "error"}


class TvAnimeHandle:
    """anime-sh's playback handle over a PlayerHandle: events() / seek() / stop(), and the `_proc` /
    `_send` the website's observer uses (pid of the job, "quit" from the Stop button)."""

    def __init__(self, handle: PlayerHandle):
        self.h = handle
        self._proc = HandleProc(handle)

    async def events(self):
        last = None
        duration = 0
        paused = False
        ended = False
        async for ev in self.h.events():
            kind = ev.get("ev")
            d = ev.get("duration_s")
            if isinstance(d, (int, float)) and d > 0:
                duration = int(d)
            if kind == "tick":
                pos = ev.get("position_s")
                paused = bool(ev.get("paused"))
                # mpv reports time-pos only when it changes: a stalled or paused stream says nothing,
                # which is what lets anime-sh give up on a stream that never starts.
                if isinstance(pos, (int, float)) and pos != last:
                    last = pos
                    yield TvPlayerEvent(int(pos), duration, paused, False)
            elif kind == "ended":
                ended = True
                p = ev.get("position_s")
                yield TvPlayerEvent(int(p if isinstance(p, (int, float)) else (last or 0)), duration, paused, True, "eof")
                return
            elif kind == "closed":
                if not ended:
                    p = ev.get("position_s")
                    yield TvPlayerEvent(int(p if isinstance(p, (int, float)) else (last or 0)), duration, paused, True,
                                        _REASON.get(ev.get("reason"), ev.get("reason") or "quit"))
                return

    async def seek(self, seconds) -> None:
        self.h.seek(float(seconds))

    async def stop(self) -> None:
        if not self.h.alive or self.h.ended:
            return                    # gone, or played out (the next open() / the screen closes it)
        self.h.stop()
        await self.h.wait_closed(STOP_GRACE_S + 1)

    def _send(self, *command) -> None:
        if command and command[0] == "quit":
            self.h.stop()

    async def wait(self) -> None:
        async for ev in self.events():
            if ev.eof:
                return


_MIME = {"HLS": "application/x-mpegURL", "DASH": "application/dash+xml", "MP4": "video/mp4"}


class TvAnimePlayer:
    """anime-sh's Player on the TV's native screen (replaces MpvPlayer when a host is configured)."""

    name = "tv"

    def __init__(self, host: BasePlayerHost):
        self.host = host

    def available(self) -> bool:
        return True

    async def play(self, stream, *, title: str, start_s: int = 0, context=None) -> TvAnimeHandle:
        from anime_sh.domain.errors import PlayerError
        from anime_sh.infra.players.mpv import _DEFAULT_UA, _is_openable, _openable_subtitles, identity_option
        if not _is_openable(stream.url):
            raise PlayerError("refused a stream address that is neither http(s) nor a local file")
        headers = dict(stream.headers)
        if not any(k.lower() == "user-agent" for k in headers):
            headers["User-Agent"] = _DEFAULT_UA
        kind = getattr(getattr(stream, "kind", None), "value", getattr(stream, "kind", None))
        req = {
            "url": stream.url, "headers": headers, "title": title, "start_s": float(start_s or 0),
            "subtitles": [{"url": s.url, "lang": s.lang, "label": s.label, "default": bool(s.default),
                           "forced": bool(getattr(s, "forced", False))} for s in _openable_subtitles(stream.subtitles)],
            "subtitles_on": bool(stream.subtitles_on), "audio_lang": stream.audio_lang or None,
            "mime": _MIME.get(str(kind)),
            "may_continue": True,        # anime-sh opens the next episode after `ended`: the screen offers a countdown
        }
        anilist = getattr(getattr(context, "anime_id", None), "anilist", None) if context is not None else None
        if anilist is not None:
            req["show"] = f"anilist:{anilist}"     # the screen remembers audio / subtitle choices per show
        tracking = None
        if context is not None:
            # The very token MpvPlayer gives mpv: --script-opts-append=watchtracker-identity=<token>.
            tracking = {"identity": identity_option(context).split("watchtracker-identity=", 1)[1]}
        handle = self.host.open(req, tracking)
        return TvAnimeHandle(handle)
