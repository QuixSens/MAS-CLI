"""Signing a spare YouTube account in, for age-restricted videos: an Edge window of its own (a throwaway profile inside
the project, nothing to do with the user's browser), where the user signs in and closes it. The cookies are then read
from that profile by a headless Edge over its DevTools protocol, and the profile is deleted: the session is never
opened again, so YouTube does not replace the cookies behind our back."""
from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import shutil
import socket
import struct
import subprocess
import time
import urllib.parse
from pathlib import Path

log = logging.getLogger(__name__)
SIGN_IN_URL = "https://accounts.google.com/ServiceLogin?" + urllib.parse.urlencode(
    {"service": "youtube", "continue": "https://www.youtube.com/"})
SIGN_IN_WAIT_S = 15 * 60
NO_WINDOW = 0x08000000
# Edge ties a Google sign-in to itself (device-bound session credentials): the cookies then live about ten minutes and
# only this browser, with its key, can renew them, so a saved copy of them is useless within hours. Without that
# feature the session is an ordinary one that yt-dlp keeps alive.
UNBOUND = "--disable-features=DeviceBoundSessions,DeviceBoundSessionJsApi,DeviceBoundSessionsDsePrewarmer," \
          "EnableBoundSessionCredentials,EnableBoundSessionCredentialsDiceSupport"
QUIET = ["--no-first-run", "--no-default-browser-check", "--disable-background-mode", "--disable-sync", UNBOUND]


def sign_in(edge: Path, profile: Path) -> str:
    """Opens the window, waits until the user closes it, and returns its cookies as a cookies.txt."""
    shutil.rmtree(profile, ignore_errors=True)
    profile.mkdir(parents=True)
    try:
        window = subprocess.Popen([str(edge), f"--user-data-dir={profile}", *QUIET, "--new-window", SIGN_IN_URL])
        _wait_closed(window, profile, SIGN_IN_WAIT_S)
        cookies = read_cookies(edge, profile)
        _report_binding(cookies)
        return netscape(cookies)
    finally:
        _remove(profile)


def _report_binding(cookies: list[dict]) -> None:
    """A session bound to the browser has cookies that last minutes (the renewal cookie shows it): said in the log."""
    left = [c["expires"] - time.time() for c in cookies if c["name"] == "__Secure-1PSIDRTS" and c.get("expires", 0) > 0]
    log.info("youtube sign-in: renewal cookie lasts %s", f"{int(min(left))} s" if left else "(none)")
    if left and min(left) < 24 * 3600:
        log.warning("youtube sign-in: Edge bound this session to itself; the saved sign-in will not last")


def _wait_closed(window: subprocess.Popen, profile: Path, limit: float) -> None:
    deadline = time.time() + limit
    try:
        window.wait(limit)
    except subprocess.TimeoutExpired:
        window.kill()                       # our own window, on our own profile
        raise TimeoutError("the sign-in window stayed open too long") from None
    while _in_use(profile) and time.time() < deadline:        # Edge can hand the window to another of its processes
        time.sleep(0.5)


def _in_use(profile: Path) -> bool:
    lock = profile / "lockfile"
    try:
        lock.unlink(missing_ok=True)        # Windows refuses while a browser holds it
    except OSError:
        return True
    return False


def read_cookies(edge: Path, profile: Path) -> list[dict]:
    port_file = profile / "DevToolsActivePort"
    port_file.unlink(missing_ok=True)
    headless = subprocess.Popen([str(edge), "--headless=new", f"--user-data-dir={profile}", "--remote-debugging-port=0",
                                 *QUIET, "about:blank"], creationflags=NO_WINDOW if os.name == "nt" else 0,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        lines: list[str] = []
        while len(lines) < 2:
            if time.time() > deadline:
                raise TimeoutError("Edge did not answer")
            time.sleep(0.2)
            with contextlib.suppress(OSError):
                lines = port_file.read_text(encoding="utf-8").split()
        with socket.create_connection(("127.0.0.1", int(lines[0])), timeout=30) as s:
            io = s.makefile("rb")
            _handshake(s, io, lines[1])
            _send(s, {"id": 1, "method": "Storage.getCookies"})
            while (answer := _receive(io)).get("id") != 1:
                pass
            _send(s, {"id": 2, "method": "Browser.close"})
        with contextlib.suppress(subprocess.TimeoutExpired):
            headless.wait(10)
        return answer["result"]["cookies"]
    finally:
        if headless.poll() is None:
            headless.kill()


def _handshake(s: socket.socket, io, path: str) -> None:
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
    status = io.readline()
    if b" 101 " not in status:
        raise ConnectionError(f"Edge refused: {status!r}")
    while io.readline() not in (b"\r\n", b""):
        pass


def _send(s: socket.socket, message: dict) -> None:
    data = json.dumps(message).encode()          # short commands only: a length under 126
    mask = os.urandom(4)
    s.sendall(bytes([0x81, 0x80 | len(data)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def _receive(io) -> dict:
    """One message from the server (unmasked, possibly in several frames)."""
    body = b""
    while True:
        head = io.read(2)
        if len(head) < 2:
            raise ConnectionError("Edge closed the connection")
        n = head[1] & 0x7F
        if n == 126:
            n = struct.unpack(">H", io.read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", io.read(8))[0]
        body += io.read(n)
        if head[0] & 0x80:
            return json.loads(body)


def netscape(cookies: list[dict]) -> str:
    out = []
    for c in cookies:
        domain = c["domain"]
        out.append("\t".join([("#HttpOnly_" if c.get("httpOnly") else "") + domain,
                              "TRUE" if domain.startswith(".") else "FALSE", c.get("path") or "/",
                              "TRUE" if c.get("secure") else "FALSE", str(max(0, int(c.get("expires") or 0))),
                              c["name"], c["value"]]))
    return "\n".join(out)


def _remove(profile: Path) -> None:
    for _ in range(20):                      # Edge lets go of its files a moment after it ends
        shutil.rmtree(profile, ignore_errors=True)
        if not profile.exists():
            return
        time.sleep(0.5)
