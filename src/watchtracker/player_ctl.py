r"""Reaching and ending mpv players: one place that knows how to stop one.

Every bundled mpv opens a control pipe (\\.\pipe\watchtracker-mpv-<pid>, set by scripts\wt-player; anime-sh opens
its own) and reports it to the tracker, so a player can be asked to quit whoever started it. `stop` is a ladder,
each step with a time limit, the next one only when the one before did not end the process:

    quit over the pipe  ->  WM_CLOSE to its window  ->  TerminateProcess

The first two let mpv shut down normally (its scripts write the last checkpoint). The last one is for a process
that no longer answers; the tracker then closes the session at its last checkpoint, at most a second old.

A pid is never trusted by itself: the process must be an mpv and no younger than the player it is taken for, and
the handle that was checked is the one that is terminated. Overlapping requests for one player share one stop.

`PlayerWatch` runs in the tracker daemon and ends players nobody can end any more: a window that Windows reports
as hung AND a pipe that does not answer, both for HUNG_AFTER_S; or a player that has been opening a file for
STUCK_OPEN_S without ever showing a window.
"""

from __future__ import annotations

import ctypes
import itertools
import json
import logging
import os
import threading
import time
from dataclasses import dataclass

from .winproc import IS_WINDOWS, ProcInfo, mpv_instance_alive, process_info

log = logging.getLogger("watchtracker.player_ctl")

QUIT_WAIT_S, CLOSE_WAIT_S, KILL_WAIT_S = 4.0, 3.0, 5.0
PROBE_S = 2.0
HUNG_AFTER_S = 30.0
STUCK_OPEN_S = 180.0
CHECK_EVERY_S = 5.0
KILLED_EXIT = 0x57EE              # our TerminateProcess exit code: "stopped answering", not an mpv error

_ids = itertools.count(1)


class PlayerUnreachable(Exception):
    """No pipe, or no answer in time."""

    def __init__(self, message: str, no_pipe: bool = False):
        super().__init__(message)
        self.no_pipe = no_pipe


def pipe_name(pid: int) -> str:
    return rf"\\.\pipe\watchtracker-mpv-{pid}"


@dataclass
class StopResult:
    pid: int
    how: str                      # gone | quit | closed | terminated | failed | not_a_player
    ms: int
    detail: str = ""

    @property
    def stopped(self) -> bool:
        return self.how in ("gone", "quit", "closed", "terminated")

    def dto(self) -> dict:
        return {"pid": self.pid, "how": self.how, "stopped": self.stopped, "ms": self.ms, "detail": self.detail}


# ---------------------------------------------------------------------------- Win32

if IS_WINDOWS:
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _u32 = ctypes.WinDLL("user32", use_last_error=True)

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD),
                    ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]

    _POV = ctypes.POINTER(_OVERLAPPED)
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, _POV]
    _k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, _POV]
    _k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, _POV, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    _k32.CancelIoEx.argtypes = [wintypes.HANDLE, _POV]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _WNDENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows.argtypes = [_WNDENUM, wintypes.LPARAM]
    _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u32.IsWindowVisible.argtypes = [wintypes.HWND]
    _u32.IsHungAppWindow.argtypes = [wintypes.HWND]
    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _u32.BringWindowToTop.argtypes = [wintypes.HWND]
    _u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _INVALID = wintypes.HANDLE(-1).value
    _GENERIC_RW, _OPEN_EXISTING, _OVERLAPPED_FLAG = 0xC0000000, 3, 0x40000000
    _ERROR_IO_PENDING, _ERROR_PIPE_BUSY = 997, 231
    _WM_CLOSE = 0x0010
    _PROCESS_TERMINATE, _PROCESS_QUERY, _SYNCHRONIZE = 0x0001, 0x1000, 0x00100000


def request(pipe: str, command: list, timeout: float = PROBE_S):
    """One mpv IPC command. Its data; PlayerUnreachable when there is no pipe or no answer within `timeout`.
    Overlapped I/O throughout: a player that has stopped answering can never block the caller."""
    if not IS_WINDOWS:
        raise PlayerUnreachable("not on this platform", no_pipe=True)
    deadline = time.monotonic() + timeout

    def left_ms() -> int:
        return max(0, int((deadline - time.monotonic()) * 1000))
    while True:
        h = _k32.CreateFileW(pipe, _GENERIC_RW, 0, None, _OPEN_EXISTING, _OVERLAPPED_FLAG, None)
        if h is not None and h != _INVALID:
            break
        err = ctypes.get_last_error()
        if err != _ERROR_PIPE_BUSY:
            raise PlayerUnreachable(f"no control pipe (error {err})", no_pipe=True)
        if left_ms() == 0:
            raise PlayerUnreachable("the control pipe stayed busy")
        _k32.WaitNamedPipeW(pipe, min(100, max(1, left_ms())))
    event = _k32.CreateEventW(None, True, False, None)

    def io(fn, buf, size) -> int:
        ov = _OVERLAPPED()
        ov.hEvent = event
        n = wintypes.DWORD()
        if not fn(h, buf, size, None, ctypes.byref(ov)):
            err = ctypes.get_last_error()
            if err != _ERROR_IO_PENDING:
                raise PlayerUnreachable(f"the player closed its pipe (error {err})")
            if _k32.WaitForSingleObject(event, left_ms()) != 0:
                _k32.CancelIoEx(h, ctypes.byref(ov))
                _k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(n), True)      # the kernel is done with ov
                raise PlayerUnreachable("no answer in time")
        if not _k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(n), True):
            raise PlayerUnreachable(f"the player closed its pipe (error {ctypes.get_last_error()})")
        return n.value
    try:
        rid = next(_ids)
        line = (json.dumps({"command": command, "request_id": rid}) + "\n").encode()
        io(_k32.WriteFile, ctypes.create_string_buffer(line, len(line)), len(line))
        pending, buf = b"", ctypes.create_string_buffer(65536)
        while True:
            got = io(_k32.ReadFile, buf, len(buf))         # first: buf is filled by the call
            pending += buf.raw[:got]
            *lines, pending = pending.split(b"\n")
            for raw in lines:                                        # events are on the same pipe: skip them
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("request_id") == rid:
                    if msg.get("error") != "success":
                        raise PlayerUnreachable(f"mpv refused: {msg.get('error')}")
                    return msg.get("data")
    finally:
        _k32.CloseHandle(event)
        _k32.CloseHandle(h)


def responds(pid: int, ipc: str | None = None, timeout: float = PROBE_S) -> bool | None:
    """Whether the player's core answers: True / False, or None when it has no pipe to ask on."""
    try:
        request(ipc or pipe_name(pid), ["get_property", "pid"], timeout)
        return True
    except PlayerUnreachable as e:
        return None if e.no_pipe else False


def windows_of(pid: int) -> list[int]:
    """The visible top-level windows of a process."""
    if not IS_WINDOWS:
        return []
    out: list[int] = []

    def each(hwnd, _):
        owner = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _u32.IsWindowVisible(hwnd):
            out.append(hwnd)
        return True
    _u32.EnumWindows(_WNDENUM(each), 0)
    return out


def window_hung(pid: int) -> bool:
    return any(_u32.IsHungAppWindow(h) for h in windows_of(pid)) if IS_WINDOWS else False


# A player is raised only over these: the viewer who has moved on to another program is not interrupted.
RAISE_OVER = ("msedge.exe", "chrome.exe", "explorer.exe", "mpv.exe", "pythonw.exe")


def _raise_window(hwnd: int) -> bool:
    """Make a window the foreground one. Windows refuses that to a process without input (the website's server), so
    this thread shares the foreground thread's input for the moment it takes."""
    fg = _u32.GetForegroundWindow()
    owner = wintypes.DWORD()
    thread = _u32.GetWindowThreadProcessId(fg, ctypes.byref(owner)) if fg else 0
    image = os.path.basename(process_info(owner.value).image or "").lower() if fg else ""
    if fg and (image not in RAISE_OVER or _u32.IsHungAppWindow(fg)):
        return False
    me = _k32.GetCurrentThreadId()
    shared = bool(thread) and thread != me and bool(_u32.AttachThreadInput(me, thread, True))
    try:
        _u32.BringWindowToTop(hwnd)
        _u32.SetForegroundWindow(hwnd)
    finally:
        if shared:
            _u32.AttachThreadInput(me, thread, False)
    return _u32.GetForegroundWindow() == hwnd


def bring_to_front(pid: int, *, wait: float = 60.0) -> bool:
    """Give a player that was just started the focus, as soon as its window is there (blocking)."""
    if not IS_WINDOWS or not pid:
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        found = windows_of(pid)
        if found:
            for _ in range(5):                  # the window may still be settling (fullscreen)
                if _u32.GetForegroundWindow() == found[0] or _raise_window(found[0]):
                    return True
                time.sleep(0.3)
            return False
        if not process_info(pid).alive:
            return False
        time.sleep(0.15)
    return False


# ---------------------------------------------------------------------------- stopping

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(pid: int) -> threading.Lock:
    with _locks_guard:
        if len(_locks) > 200:
            for k in [k for k, v in _locks.items() if not v.locked()]:
                del _locks[k]
        return _locks.setdefault(pid, threading.Lock())


def _is_player(info: ProcInfo, started_ms: int | None) -> bool:
    if info.image and not os.path.basename(info.image).lower().startswith("mpv"):
        return False
    return not (info.create_ms is not None and started_ms is not None and info.create_ms > started_ms + 5000)


def stop(pid: int, *, started_ms: int | None = None, ipc: str | None = None, quit_wait: float = QUIT_WAIT_S,
         close_wait: float = CLOSE_WAIT_S, kill: bool = True) -> StopResult:
    """End one player (see the module text). Blocking, at most quit_wait + close_wait + KILL_WAIT_S."""
    began = time.monotonic()

    def result(how: str, detail: str = "") -> StopResult:
        r = StopResult(pid, how, round((time.monotonic() - began) * 1000), detail)
        if how not in ("gone", "quit"):
            log.warning("player %s: %s after %d ms%s", pid, how, r.ms, f" ({detail})" if detail else "")
        return r
    if not IS_WINDOWS or not pid:
        return result("failed", "not on this platform")
    with _lock_for(pid):
        info = process_info(pid)
        if not info.alive:
            return result("gone")
        if not _is_player(info, started_ms):
            return result("not_a_player", "the pid belongs to another process now")
        h = _k32.OpenProcess(_PROCESS_TERMINATE | _PROCESS_QUERY | _SYNCHRONIZE, False, pid)
        if not h:
            return result("gone" if not process_info(pid).alive else "failed", "no access to the process")
        try:
            # With the handle open the pid cannot be reused: look once more that it is still the same process.
            if not _is_player(process_info(pid), started_ms):
                return result("not_a_player", "the pid belongs to another process now")

            def ended(seconds: float) -> bool:
                return _k32.WaitForSingleObject(h, int(max(0.0, seconds) * 1000)) == 0
            deadline = time.monotonic() + quit_wait
            try:
                request(ipc or pipe_name(pid), ["quit"], min(PROBE_S, quit_wait))
                if ended(deadline - time.monotonic()):
                    return result("quit")
                why = "quit accepted but the process stayed"
            except PlayerUnreachable as e:
                # A pipe closing under the request is mpv already going away.
                if ended(min(0.5, quit_wait)):
                    return result("quit")
                why = str(e)
            for w in windows_of(pid):
                _u32.PostMessageW(w, _WM_CLOSE, 0, 0)
            if ended(close_wait):
                return result("closed", why)
            if not kill:
                return result("failed", why)
            if not _k32.TerminateProcess(h, KILLED_EXIT):
                return result("gone" if ended(0.2) else "failed", f"{why}; TerminateProcess error {ctypes.get_last_error()}")
            return result("terminated" if ended(KILL_WAIT_S) else "failed", why)
        finally:
            _k32.CloseHandle(h)


def stop_instance(row, **kw) -> StopResult:
    """Stop a player_instance row (pid, started_at, ipc_path)."""
    return stop(int(row["pid"] or 0), started_ms=row["started_at"], ipc=row["ipc_path"], **kw)


# ---------------------------------------------------------------------------- the daemon's watch

class PlayerWatch:
    """Ends players that can no longer be ended by their own window (see the module text)."""

    def __init__(self, *, clock=time.monotonic, alive=mpv_instance_alive, hung=window_hung, answers=responds,
                 windows=windows_of, stopper=stop_instance, now_ms=lambda: int(time.time() * 1000)):
        self.clock, self.alive, self.hung, self.answers = clock, alive, hung, answers
        self.windows, self.stopper, self.now_ms = windows, stopper, now_ms
        self._since: dict[str, float] = {}
        self._last = None

    def check(self, conn) -> list[StopResult]:
        if not IS_WINDOWS and self.windows is windows_of:
            return []
        now = self.clock()
        if self._last is not None and now - self._last > 4 * CHECK_EVERY_S:
            self._since.clear()             # the machine slept, or the daemon was held up: start counting again
        self._last = now
        rows = conn.execute("SELECT id, pid, started_at, ipc_path FROM player_instance"
                            " WHERE status='active' AND pid IS NOT NULL").fetchall()
        out, seen = [], set()
        for r in rows:
            if not self.alive(r["pid"], r["started_at"]):
                continue
            why = self._trouble(conn, r)
            if why is None:
                continue
            seen.add(r["id"])
            first = self._since.setdefault(r["id"], now)
            if now - first >= HUNG_AFTER_S:
                log.warning("player %s (pid %s) %s; ending it", r["id"], r["pid"], why)
                out.append(self.stopper(r))
                seen.discard(r["id"])
        for k in [k for k in self._since if k not in seen]:
            del self._since[k]
        return out

    def _trouble(self, conn, r) -> str | None:
        if self.hung(r["pid"]):
            # A busy window alone is not enough: the core must be dead too.
            return "does not respond" if self.answers(r["pid"], r["ipc_path"]) is False else None
        if self.now_ms() - (r["started_at"] or 0) < STUCK_OPEN_S * 1000 or self.windows(r["pid"]):
            return None
        opening = conn.execute("SELECT 1 FROM playback_session WHERE instance_id=? AND state='active'"
                               " AND first_play_at IS NULL AND media_id IS NULL", (r["id"],)).fetchone()
        return "never opened its file and has no window" if opening else None
