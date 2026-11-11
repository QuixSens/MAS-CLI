"""Real-playback harness: a real mpv *window*, real window messages, real streams.

Why this exists: the other suites either run headless (vo=null, no window, so no mouse, no overlay, no osd-width) or inject
clicks with mpv's `mouse` command. This drives the player the way Windows does: WM_MOUSEMOVE / WM_LBUTTONDOWN / WM_KEYDOWN are
posted to mpv's own window, so they travel mpv's real input path (w32 window proc -> input layer -> key bindings -> wt-player).
Messages are *posted* to the window (the physical cursor is not moved and focus is not stolen).

An independent IPC connection with a reader thread collects replies, property changes and mpv's own log lines (including Lua
errors) so a test can assert "no errors" rather than hope.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

user32 = ctypes.windll.user32
user32.SetProcessDPIAware()

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN, WM_RBUTTONUP = 0x200, 0x201, 0x202, 0x204, 0x205
WM_MOUSEWHEEL, WM_KEYDOWN, WM_KEYUP = 0x20A, 0x100, 0x101

VK = {"SPACE": 0x20, "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28, "ENTER": 0x0D, "ESC": 0x1B, "TAB": 0x09,
      "BS": 0x08, "F11": 0x7A, "PGUP": 0x21, "PGDWN": 0x22}


def _find_windows(pid: int) -> list[int]:
    out: list[int] = []
    cb = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def each(hwnd, _):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            if buf.value == "mpv":
                out.append(hwnd)
        return True

    user32.EnumWindows(cb(each), 0)
    return out


def list_pipes(prefix: str) -> list[str]:
    try:
        return [n for n in os.listdir(r"\\.\pipe") if n.startswith(prefix)]
    except OSError:
        return []


class Ipc:
    """A second, independent JSON-IPC client with a reader thread. Replies are matched by request_id."""

    def __init__(self, pipe: str, timeout: float = 30.0, log_level: str | None = None):
        # TWO connections. On a synchronous Windows pipe handle a pending read blocks every write, so the connection a thread
        # reads events from is never written to after the read starts; commands go over a second, request/reply-only one.
        self.f = self._open(pipe, timeout)        # commands: replies only, read synchronously
        self.rid = 0
        self.lock = threading.Lock()
        self.logs: list[str] = []
        self.events: list[dict] = []
        self.dead = False
        self._cmd_raw("disable_event", "all")
        self.ev = self._open(pipe, timeout)       # events + mpv's log lines: written once, then only read
        self.ev.write((json.dumps({"command": ["request_log_messages", log_level or "info"]}) + "\n").encode())
        self.t = threading.Thread(target=self._read, daemon=True)
        self.t.start()

    @staticmethod
    def _open(pipe, timeout):
        end = time.time() + timeout
        while time.time() < end:
            try:
                return open(pipe, "r+b", buffering=0)
            except OSError:
                time.sleep(0.1)
        raise RuntimeError(f"mpv IPC {pipe} did not open")

    def _readline(self) -> bytes:
        buf = b""
        while not buf.endswith(b"\n"):
            ch = self.f.read(1)
            if not ch:
                return b""
            buf += ch
        return buf

    def _cmd_raw(self, *args):
        with self.lock:
            self.rid += 1
            rid = self.rid
            self.f.write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
            while True:
                line = self._readline()
                if not line:
                    raise RuntimeError("mpv closed the pipe")
                m = json.loads(line)
                if m.get("request_id") == rid:
                    return m

    def _read(self):
        buf = b""
        try:
            while True:
                ch = self.ev.read(4096)
                if not ch:
                    break
                buf += ch
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if m.get("event") == "log-message":
                        self.logs.append(f"[{m.get('prefix')}] [{m.get('level')}] {m.get('text', '').rstrip()}")
                    elif "event" in m:
                        self.events.append(m)
        except (OSError, ValueError):
            pass
        self.dead = True

    def cmd(self, *args, timeout: float = 10.0):
        try:
            m = self._cmd_raw(*args)
        except (OSError, RuntimeError) as e:
            self.dead = True
            raise RuntimeError(f"mpv gone: {e}") from None
        if m.get("error") != "success":
            raise RuntimeError(f"{args[:3]}: {m.get('error')}")
        return m.get("data")

    def get(self, name, default=None):
        try:
            return self.cmd("get_property", name)
        except RuntimeError:
            return default

    def set(self, name, value):
        return self.cmd("set_property", name, value)

    def wait(self, name, pred, timeout=15.0, step=0.1):
        end = time.time() + timeout
        v = None
        while time.time() < end:
            v = self.get(name)
            if pred(v):
                return v
            time.sleep(step)
        raise TimeoutError(f"{name} stayed {v!r}")

    def close(self):
        try:
            self.f.close()
        except OSError:
            pass


class Win:
    """Real window messages to mpv's window."""

    def __init__(self, pid: int, timeout: float = 40.0):
        self.pid = pid
        end = time.time() + timeout
        self.hwnd = None
        while time.time() < end:
            w = _find_windows(pid)
            if w:
                self.hwnd = w[0]
                break
            time.sleep(0.2)
        if not self.hwnd:
            raise RuntimeError("mpv window did not appear")

    def client_size(self):
        r = wt.RECT()
        user32.GetClientRect(self.hwnd, ctypes.byref(r))
        return r.right, r.bottom

    @staticmethod
    def _lp(x, y):
        return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)

    def move(self, x, y):
        user32.PostMessageW(self.hwnd, WM_MOUSEMOVE, 0, self._lp(x, y))
        time.sleep(0.06)

    def click(self, x, y, right=False, gap=0.06):
        """Move, press, release - exactly the messages a mouse sends."""
        self.move(x, y)
        d, u = (WM_RBUTTONDOWN, WM_RBUTTONUP) if right else (WM_LBUTTONDOWN, WM_LBUTTONUP)
        user32.PostMessageW(self.hwnd, d, 0x0002 if right else 0x0001, self._lp(x, y))
        time.sleep(gap)
        user32.PostMessageW(self.hwnd, u, 0, self._lp(x, y))
        time.sleep(0.12)

    def drag(self, x0, y0, x1, y1, steps=8):
        self.move(x0, y0)
        user32.PostMessageW(self.hwnd, WM_LBUTTONDOWN, 1, self._lp(x0, y0))
        time.sleep(0.08)
        for i in range(1, steps + 1):
            x = x0 + (x1 - x0) * i / steps
            y = y0 + (y1 - y0) * i / steps
            user32.PostMessageW(self.hwnd, WM_MOUSEMOVE, 1, self._lp(x, y))
            time.sleep(0.15)
        user32.PostMessageW(self.hwnd, WM_LBUTTONUP, 0, self._lp(x1, y1))
        time.sleep(0.15)

    def wheel(self, x, y, notches=1):
        pt = wt.POINT(int(x), int(y))
        user32.ClientToScreen(self.hwnd, ctypes.byref(pt))
        delta = (120 * notches) & 0xFFFF
        user32.PostMessageW(self.hwnd, WM_MOUSEWHEEL, delta << 16, ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF))
        time.sleep(0.12)

    def key(self, name: str):
        """A key press by name: VK name from VK, or a single character."""
        vk = VK.get(name.upper()) if len(name) > 1 else None
        if vk is None:
            if len(name) != 1:
                raise ValueError(name)
            vk = ord(name.upper()) if name.isalpha() or name.isdigit() else {",": 0xBC, ".": 0xBE, "[": 0xDB, "]": 0xDD, "?": 0xBF}[name]
        ext = 0x01000000 if vk in (0x21, 0x22, 0x25, 0x26, 0x27, 0x28) else 0     # arrows/page keys are "extended" keys
        user32.PostMessageW(self.hwnd, WM_KEYDOWN, vk, 0x00000001 | ext)
        time.sleep(0.04)
        user32.PostMessageW(self.hwnd, WM_KEYUP, vk, 0xC0000001 | ext)
        time.sleep(0.12)


class Run:
    """Attach to an already-started mpv (found by IPC pipe) and give both an IPC client and a Win."""

    def __init__(self, pipe: str, pid: int | None = None, log_level: str = "info"):
        self.ipc = Ipc(pipe, log_level=log_level)
        self.pid = pid or self.ipc.get("pid") or self._pid_from_pipe()
        self.win = Win(self.pid)

    def _pid_from_pipe(self):
        raise RuntimeError("pid unknown")

    # -- conveniences used by scenarios
    def size(self):
        d = self.ipc.get("osd-dimensions") or {}
        return d.get("w") or self.win.client_size()[0], d.get("h") or self.win.client_size()[1]

    def errors(self, ignore=()):
        bad = []
        for l in self.ipc.logs:
            if re.search(r"\[(e|f)\]|\bError\b|stack traceback|attempt to", l) and not any(i in l for i in ignore):
                bad.append(l)
        return bad


def _hits(self, wake=True):
    """The clickable rectangles of the last frame (wt-player's own list): {id: hit}. wake=True moves the pointer first so the controls are shown."""
    if wake:
        w, h = self.size()
        self.win.move(w // 2, h - 120)
        time.sleep(0.5)
    n = len(self.ipc.logs)
    self.ipc.cmd("script-message-to", "wt_player", "wt-hits")
    end = time.time() + 3
    while time.time() < end:
        for l in self.ipc.logs[n:]:
            if "HITS " in l:
                data = json.loads(l.split("HITS ", 1)[1])
                return {h["id"]: h for h in data["hits"]}
        time.sleep(0.05)
    return {}


def _click_id(self, hid, right=False):
    hits = self.hits(wake=False) or self.hits()
    h = hits.get(hid)
    if not h:
        raise AssertionError(f"no control {hid!r} on screen (have {sorted(hits)})")
    self.win.click((h["x0"] + h["x1"]) / 2, (h["y0"] + h["y1"]) / 2, right=right)
    return h


Run.hits = _hits
Run.click_id = _click_id


def _place(self, x=60, y=60, w=1100, h=620):
    """Put the window at a known place and size (small, so a person's pointer rarely crosses it while a test runs)."""
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
    rc = wt.RECT()
    user32.GetWindowRect(self.hwnd, ctypes.byref(rc))
    user32.SetWindowPos(self.hwnd, 0, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
    time.sleep(0.8)


Win.place = _place


# ---------------------------------------------------------------------------------------------------------------- physical input
# The user's pointer and keyboard are driven for real: SetCursorPos + mouse_event + keybd_event with the mpv window in the
# foreground, i.e. exactly what a hand does. (Set RP_PHYSICAL=0 to fall back to posted window messages.)
PHYSICAL = os.environ.get("RP_PHYSICAL", "1") != "0"
_ME = {"move": 0x0001, "ld": 0x0002, "lu": 0x0004, "rd": 0x0008, "ru": 0x0010, "wheel": 0x0800}
_VKS = {"SHIFT": 0x10}


def _screen(self, x, y):
    pt = wt.POINT(int(x), int(y))
    user32.ClientToScreen(self.hwnd, ctypes.byref(pt))
    return pt.x, pt.y


def _focus(self):
    user32.keybd_event(0x12, 0, 0, 0)               # ALT tap lets SetForegroundWindow through
    user32.SetForegroundWindow(self.hwnd)
    user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.25)
    # a real click on the title bar activates the window for keyboard AND mouse input without touching the player
    sx, sy = self._screen(self.client_size()[0] // 2, -14)
    user32.SetCursorPos(sx, sy)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.3)


def _p_move(self, x, y):
    sx, sy = self._screen(x, y)
    user32.SetCursorPos(sx, sy)
    # a tiny real motion so the OS reports WM_MOUSEMOVE even when the cursor was already there
    user32.mouse_event(_ME["move"], 1, 0, 0, 0)
    user32.mouse_event(_ME["move"], -1, 0, 0, 0)
    time.sleep(0.12)


def _p_click(self, x, y, right=False, gap=0.06):
    self.move(x, y)
    d, u = (_ME["rd"], _ME["ru"]) if right else (_ME["ld"], _ME["lu"])
    user32.mouse_event(d, 0, 0, 0, 0)
    time.sleep(gap)
    user32.mouse_event(u, 0, 0, 0, 0)
    time.sleep(0.15)


def _p_drag(self, x0, y0, x1, y1, steps=8):
    self.move(x0, y0)
    user32.mouse_event(_ME["ld"], 0, 0, 0, 0)
    time.sleep(0.1)
    for i in range(1, steps + 1):
        sx, sy = self._screen(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
        user32.SetCursorPos(sx, sy)
        user32.mouse_event(_ME["move"], 1, 0, 0, 0)
        user32.mouse_event(_ME["move"], -1, 0, 0, 0)
        time.sleep(0.15)
    user32.mouse_event(_ME["lu"], 0, 0, 0, 0)
    time.sleep(0.2)


def _p_wheel(self, x, y, notches=1):
    self.move(x, y)
    user32.mouse_event(_ME["wheel"], 0, 0, (120 * notches) & 0xFFFFFFFF if notches > 0 else (-120 * -notches) & 0xFFFFFFFF, 0)
    time.sleep(0.15)


def _p_key(self, name):
    shift = False
    if len(name) > 1 and name.lower().startswith("shift+"):
        shift, name = True, name[6:]
    vk = VK.get(name.upper()) if len(name) > 1 else None
    if vk is None:
        if len(name) != 1:
            raise ValueError(name)
        if name == "?":
            shift, vk = True, 0xBF
        else:
            vk = ord(name.upper()) if name.isalnum() else {",": 0xBC, ".": 0xBE, "[": 0xDB, "]": 0xDD}[name]
    ext = 1 if vk in (0x21, 0x22, 0x25, 0x26, 0x27, 0x28) else 0
    sc = user32.MapVirtualKeyW(vk, 0)
    if shift:
        user32.keybd_event(0x10, user32.MapVirtualKeyW(0x10, 0), 0, 0)
    user32.keybd_event(vk, sc, ext, 0)
    time.sleep(0.04)
    user32.keybd_event(vk, sc, ext | 2, 0)
    if shift:
        user32.keybd_event(0x10, user32.MapVirtualKeyW(0x10, 0), 2, 0)
    time.sleep(0.15)


if PHYSICAL:
    Win._screen, Win.focus = _screen, _focus
    Win.move, Win.click, Win.drag, Win.wheel, Win.key = _p_move, _p_click, _p_drag, _p_wheel, _p_key
    _orig_place = Win.place

    def _place_focus(self, *a, **k):
        _orig_place(self, *a, **k)
        self.focus()

    Win.place = _place_focus


def _double_click(self, x, y):
    """Two presses at one spot inside the system double-click time (what a person's quick double click is)."""
    if PHYSICAL:
        self.move(x, y)
        for _ in range(2):
            user32.mouse_event(_ME["ld"], 0, 0, 0, 0)
            time.sleep(0.03)
            user32.mouse_event(_ME["lu"], 0, 0, 0, 0)
            time.sleep(0.06)
    else:
        lp = self._lp(x, y)
        self.move(x, y)
        user32.PostMessageW(self.hwnd, WM_LBUTTONDOWN, 1, lp); user32.PostMessageW(self.hwnd, WM_LBUTTONUP, 0, lp)
        user32.PostMessageW(self.hwnd, 0x203, 1, lp); user32.PostMessageW(self.hwnd, WM_LBUTTONUP, 0, lp)
    time.sleep(0.2)


Win.double_click = _double_click
