"""Playback jobs: from "Play" until mpv is playing (or has failed).

A job is ephemeral bookkeeping for the browser - which mpv process was
started for which request, and how that went. It is not history: the
session, its positions and its viewing time are recorded by the mpv observer
and the ingester, as for every other way of playing. "Now playing" is read
from watch.db, not from here, so it survives a restart of the website.

mpv is started detached, so closing the website never stops a film. Ending one is
always `watchtracker.player_ctl.stop` (quit, then close its window, then end the
process); `Jobs.supersede` ends the website's other players when a new one starts.
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from dataclasses import dataclass, field

from watchtracker import launch, player_ctl
from watchtracker.player_ctl import KILLED_EXIT
from watchtracker.winproc import UNKNOWN_EXIT, ProcessWatch

log = logging.getLogger("watchweb.jobs")

# mpv's exit codes (mpv(1) "EXIT CODES").
_MPV_EXIT = {0: "mpv closed", 1: "mpv could not start (initialization error)",
             2: "mpv could not open the file", 3: "some files could not be played", 4: "mpv was stopped",
             KILLED_EXIT: "mpv stopped responding and was closed"}
DEDUPE_S = 4.0
KEEP_JOBS = 50
SESSION_GRACE_S = 5.0
# How long mpv may stay open with nothing playing before the page says so.
OPENING_NOTICE_S = 30.0
ACTIVE = ("resolving", "launching", "playing")


@dataclass
class Job:
    id: str
    kind: str
    target: dict
    label: str
    start: float
    created_at: float = field(default_factory=time.time)
    # local: launching -> playing -> ended | failed
    # anime: resolving -> launching -> playing (-> launching: auto-next) -> ended | failed | cancelled
    # video: resolving -> launching -> playing -> ended | failed   (MovieBox bridge; mpv watched by pid)
    state: str = "launching"
    pid: int | None = None
    episode: float | None = None
    events: list = field(default_factory=list)
    session_id: str | None = None
    exit_code: int | None = None
    message: str | None = None
    sign_in: bool = False                             # youtube: it failed for want of a sign-in; the page asks for one
    details: list = field(default_factory=list)       # per-source outcomes of a failed play, for the page
    _proc: object = None
    _path: str = ""
    _exited_at: float | None = None
    _task: object = None
    _handle: object = None
    _stopping: bool = False
    _from_start_pending: bool = False
    _noticed_slow: bool = False
    _attached_at: float | None = None
    _on_open_failed: object = None                    # (exit code) -> None: another release may be tried
    _loop: object = None                              # video: the event loop its fallback runs on
    _tried: list = field(default_factory=list)        # video: the release files already tried
    _min_resolution: int | None = None                # video: the resolution a fallback looks for first
    _allow_lower: bool = False                        # video: Continue / History may end up below it
    _wanted: dict | None = None                       # video: the release (attributes) a fallback stays close to
    _start_at: float | None = None                    # video: takes over from a film whose link died, at this position
    _on_playing: object = None                        # () -> None, once, when the tracker saw playback start
    # youtube: {"fallback": True} = our players could not open it, the page may ask for YouTube's frame;
    # {"item_id", "video", ...} = the page plays it in YouTube's frame (the screen of tvplayer.WebPlayerHost)
    embed: dict | None = None

    def dto(self) -> dict:
        return {"id": self.id, "kind": self.kind, "target": self.target, "label": self.label,
                "start": self.start, "created_at": int(self.created_at * 1000), "state": self.state,
                "pid": self.pid, "session_id": self.session_id, "exit_code": self.exit_code,
                "message": self.message, "episode": self.episode, "details": self.details,
                "events": self.events[-40:], **({"embed": self.embed} if self.embed is not None else {}),
                **({"sign_in": True} if self.sign_in else {})}

    def emit(self, kind: str, **data) -> None:
        """A structured status event (anime jobs); the newest 200 are kept."""
        self.events.append({"seq": len(self.events) + 1, "t": int(time.time() * 1000), "kind": kind, **data})
        del self.events[:-200]


class Jobs:
    def __init__(self, paths, *, find_session, ensure_daemon, mpv_env=None, mpv_extra_args=None,
                 find_failed=None, stop_others=None):
        self.paths = paths
        self.find_session = find_session          # (pid, since_ms) -> session id | None
        self.find_failed = find_failed or (lambda pid, since: False)     # the tracker saw that player fail to open
        self.stop_others = stop_others            # (job) -> None, blocking: end the website's other players
        self.ensure_daemon = ensure_daemon
        self.mpv_env = dict(mpv_env or {})        # tests only (set in Python, never from a request)
        self.mpv_extra_args = list(mpv_extra_args or [])
        self._jobs: dict[str, Job] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False
        self._thread = threading.Thread(target=self._monitor, name="watchweb-jobs", daemon=True)
        self._thread.start()

    def active(self) -> list[Job]:
        with self._lock:
            return [j for j in self._jobs.values() if j.state in ACTIVE]

    def get(self, job_id) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def recent(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: -j.created_at)[:10]

    def newest(self) -> float:
        """When the latest job was asked for (0: none)."""
        with self._lock:
            return max((j.created_at for j in self._jobs.values()), default=0.0)

    def register(self, *, kind: str, target: dict, label: str, start: float, state: str) -> Job:
        """A job driven elsewhere (anime: an asyncio task in the anime service)."""
        with self._lock:
            job = Job(id=f"j{next(self._ids)}", kind=kind, target=target, label=label, start=start, state=state)
            self._jobs[job.id] = job
            for old in sorted(self._jobs.values(), key=lambda j: j.created_at)[:-KEEP_JOBS]:
                if old.state not in ACTIVE:
                    self._jobs.pop(old.id, None)
            return job

    def attach(self, job: Job, pid: int) -> None:
        """mpv started by someone else for this job (the MovieBox bridge): watched by pid."""
        job._proc, job.pid = ProcessWatch(pid), pid
        job._attached_at, job._exited_at, job._noticed_slow = time.time(), None, False
        self._wake.set()

    def attach_handle(self, job: Job, handle) -> None:
        """The TV: the native player screen opened for this job, watched like a process (see tvplayer.HandleProc)."""
        from .tvplayer import HandleProc
        job._proc = HandleProc(handle)
        job.pid = job._proc.pid
        job._attached_at, job._exited_at, job._noticed_slow = time.time(), None, False
        self._wake.set()

    def start_local(self, path: str, *, start: float, label: str, target: dict, extra: list[str] | None = None) -> Job:
        with self._lock:
            for j in self._jobs.values():
                if j._path == path and j.state == "launching" and time.time() - j.created_at < DEDUPE_S:
                    return j      # a double click is one request
            job = Job(id=f"j{next(self._ids)}", kind="local", target=target, label=label, start=start)
            job._path = path
            self._jobs[job.id] = job
            for old in sorted(self._jobs.values(), key=lambda j: j.created_at)[:-KEEP_JOBS]:
                if old.state not in ("launching", "playing"):
                    self._jobs.pop(old.id, None)
        self._spawn_mpv(job, path, start, extra)
        return job

    def relaunch(self, job: Job, path: str, *, start: float, extra: list[str] | None = None) -> bool:
        """The same job's player once more, with other options. Not when the viewer has started something else since."""
        with self._lock:
            newer = any(j.created_at > job.created_at and j.state in ACTIVE for j in self._jobs.values())
        if newer or job._stopping:
            job.state, job.message = "ended", "stopped"
            return False
        job.state = "launching"
        self._spawn_mpv(job, path, start, extra)
        return job.state != "failed"

    def _spawn_mpv(self, job: Job, path: str, start: float, extra: list[str] | None) -> None:
        try:
            self.ensure_daemon()
            extra = list(self.mpv_extra_args) + list(extra or [])
            if self.mpv_env.get("WATCHWEB_TEST_IPC_DIR"):
                extra.append(f"--input-ipc-server=\\\\.\\pipe\\watchweb-test-{job.id}")
            proc = launch.spawn_detached(self.paths, path, start=start, source="web", extra=extra,
                                         env_extra=self.mpv_env)
        except Exception as e:  # noqa: BLE001 - reported to the page, logged here
            log.exception("could not start mpv for %s", job.id)
            job.state, job.message = "failed", f"could not start mpv: {e}"
            return
        job._proc, job.pid, job._exited_at = proc, proc.pid, None
        job._attached_at = time.time()
        log.info("job %s: mpv pid %s for %r at %.1fs", job.id, proc.pid, job.label, start)
        self.supersede(job)
        self._wake.set()

    def stop(self):
        self._stop = True
        self._wake.set()

    def supersede(self, job: Job) -> None:
        """This job's player has been started: end the website's earlier ones (blocking; never raises). One film
        at a time - the previous one would play on underneath, and an unresponsive one would stay for good.
        Only now, so that a film that cannot be opened does not cost the viewer the one they are watching."""
        if self.stop_others is None:
            return
        threading.Thread(target=player_ctl.bring_to_front, args=(job.pid,), daemon=True, name="focus-player").start()
        try:
            self.stop_others(job)
        except Exception:  # noqa: BLE001 - the new film must start whatever happened to the old one
            log.exception("job %s: ending the previous player failed", job.id)

    def _monitor(self):
        while not self._stop:
            busy = False
            for job in self.active():
                busy = True
                try:
                    self._watch(job)
                except Exception:  # noqa: BLE001 - one job's problem must not stop the others being watched
                    log.exception("job %s: watching it failed", job.id)
                    job.state, job.message = "failed", "the website lost track of this player; see logs\\web.log"
            self._wake.wait(0.3 if busy else 5.0)
            self._wake.clear()

    def _watch(self, job: Job) -> None:
        proc = job._proc
        if proc is None:
            return
        if job.session_id is None:
            try:
                # A player screen shares the app's pid with every other item: only sessions since it opened.
                since = getattr(proc, "since_ms", None) or int(job.created_at * 1000) - 2000
                job.session_id = self.find_session(job.pid, since)
            except Exception:  # noqa: BLE001 - database busy: try again next round
                pass
            if job.session_id and job.state == "launching":
                job.state = "playing"
                started, job._on_playing = job._on_playing, None
                if started is not None:
                    started()
        code = proc.poll()
        if code is None:
            # A window is open, but only the tracker can say that anything plays.
            if job.state == "launching" and not job._noticed_slow and \
                    time.time() - (job._attached_at or job.created_at) > OPENING_NOTICE_S:
                job._noticed_slow = True
                if getattr(proc, "is_player", False):
                    job.emit("status", message="The player is open but nothing has started playing yet. "
                                               "The stream may be slow or dead; press Back to give up.")
                else:
                    job.emit("status", message="mpv is open but nothing has started playing yet. "
                                               "The stream may be slow or dead; close mpv to give up.")
            return
        if code == UNKNOWN_EXIT and job.session_id is None:
            # It was gone before it could be watched: the tracker knows whether it failed to open its source.
            job._exited_at = job._exited_at or time.time()
            if self.find_failed(job.pid, int(job.created_at * 1000) - 2000):
                code = 2
            elif time.time() - job._exited_at < SESSION_GRACE_S:
                return
            else:
                code = 0
        elif code == UNKNOWN_EXIT:
            code = 0
        if code in (2, 3) and job.session_id is None and job._on_open_failed is not None and not job._stopping:
            retry, job._on_open_failed = job._on_open_failed, None
            job._proc, job.pid, job.state = None, None, "resolving"
            log.info("job %s: mpv could not open the stream (exit %s)", job.id, code)
            retry(code)
            return
        if code == 0 and job.session_id is None:
            # mpv is gone; give the ingester a moment to commit its last events
            # before concluding that nothing was played.
            job._exited_at = job._exited_at or time.time()
            if time.time() - job._exited_at < SESSION_GRACE_S:
                return
        job.exit_code = code
        if getattr(proc, "is_player", False):          # the TV's player screen, not an mpv process
            err = (proc.handle.error or {}).get("message")
            if code == 0 and job.session_id:
                job.state, job.message = "ended", "player closed"
            elif code == 0:
                job.state, job.message = "ended", "player closed before playback started"
            else:
                job.state = "failed"
                job.message = f"the player reported an error: {err}" if err else "the player could not play this"
        elif code == 0 and job.session_id:
            job.state, job.message = "ended", _MPV_EXIT[0]
        elif code == 0:
            job.state, job.message = "ended", "mpv closed before playback started"
        elif job._stopping:
            job.state, job.message = "ended", "stopped"
        elif job.session_id and code not in _MPV_EXIT or job.session_id and code == 1:
            job.state, job.message = "ended", "mpv ended unexpectedly; your place is saved"
        else:
            job.state = "failed"
            job.message = _MPV_EXIT.get(code, f"mpv exited with code {code}")
        log.info("job %s: %s (exit %s)", job.id, job.state, code)
