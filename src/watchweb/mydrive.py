"""My Drive: the videos in the viewer's own Google Drive, played with seeking through a local rclone server.

The viewer keeps a separate Google account for files transferred from OMDrive / GDFlix. rclone (tools\\rclone)
signs in to it once, read-only (`drive.readonly`); its key stays in data\\rclone\\rclone.conf on this PC and
is never sent anywhere else.

Playing: `rclone serve http` listens on 127.0.0.1 only, under a secret path prefix, and answers byte ranges,
so mpv can seek. The port and prefix are kept in data\\web\\mydrive.json, so a file's address stays the same
from one day to the next and the tracker finds its resume point again (it stores the address with the secret
prefix redacted: it is longer than 48 characters).

The browser never sends a Drive path: it gets opaque ids from a listing (an HMAC of the path under a secret
of this process), as for local files.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .localmedia import VIDEO_EXTENSIONS
from .olamovies import norm

log = logging.getLogger(__name__)

REMOTE = "wtdrive"
LIST_TTL_S = 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class DriveError(Exception):
    def __init__(self, message: str, status: int = 409, code: str = "drive"):
        super().__init__(message)
        self.status, self.code = status, code


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


_SXE = re.compile(r"(?i)\bS(\d{1,2})[ ._-]?E(\d{1,3})\b")


def matches(name: str, title: str, season: int, episode: int, year: int | None) -> bool:
    """A Drive file of this film / episode: its name starts with the title's words; an episode also needs
    its SxxEyy, a film no SxxEyy and (if the name has one) the same year."""
    words = norm(re.sub(r"[._]", " ", name))
    want = norm(title)
    if not want or not (words == want or words.startswith(want + " ")):
        return False
    # "Panchayat Returns S04E05" is another show: after the title comes a year, SxxEyy / Sxx / season, or quality.
    rest = words[len(want):].split()
    if rest and not re.fullmatch(r"(19|20)\d\d|s\d{1,2}(e\d{1,3})?|season|\d{3,4}p|4k|uhd|mkv|mp4", rest[0]):
        return False
    m = _SXE.search(name)
    if season or episode:
        return bool(m) and int(m.group(1)) == season and int(m.group(2)) == episode
    if m:
        return False
    years = [int(y) for y in re.findall(r"\b(19\d\d|20\d\d)\b", name)]
    return not (year and years and all(abs(y - year) > 1 for y in years))


class MyDrive:
    def __init__(self, root: Path, data: Path, logs: Path):
        self.exe = root / "tools" / "rclone" / "rclone.exe"
        self.conf = data / "rclone" / "rclone.conf"
        self.state_file = data / "web" / "mydrive.json"
        self.log_file = logs / "rclone-serve.log"
        self._secret = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._list: tuple[float, list[dict]] | None = None
        self._ids: dict[str, str] = {}
        self._serve: subprocess.Popen | None = None
        self._connect: subprocess.Popen | None = None
        self._connect_log: str = ""
        self._account: str | None = None

    # ------------------------------------------------------------ rclone
    def _run(self, *args: str, timeout: float = 120) -> str:
        if not self.exe.is_file():
            raise DriveError("rclone is not installed: run Setup-WatchTracker.cmd (it fetches tools\\rclone)",
                             503, "no_rclone")
        try:
            r = subprocess.run([str(self.exe), *args, "--config", str(self.conf)], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout,
                               creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise DriveError("Google Drive did not answer in time", 504, "drive_timeout") from None
        if r.returncode != 0:
            text = (r.stderr or r.stdout)
            if re.search(r"invalid_grant|expired or revoked|cannot fetch token|empty token|couldn't fetch token", text, re.I):
                # Google ended the sign-in: an OAuth client in "Testing" does so after 7 days.
                raise DriveError("Google ended this PC's Drive sign-in (a client in Testing mode does so every 7 days). "
                                 "Press Reconnect.", 401, "drive_expired")
            why = text.strip().splitlines()[-1:] or ["rclone failed"]
            raise DriveError(f"rclone: {why[0][:300]}", 502, "drive_failed")
        return r.stdout

    def connected(self) -> bool:
        try:
            text = self.conf.read_text(encoding="utf-8")
        except OSError:
            return False
        return f"[{REMOTE}]" in text and "token" in text

    def status(self) -> dict:
        connecting = self._connect is not None and self._connect.poll() is None
        return {"installed": self.exe.is_file(), "connected": self.connected(), "connecting": connecting,
                "account": self._account if self.connected() else None,
                "serving": self._serve is not None and self._serve.poll() is None}

    def connect(self, client_id: str | None = None, client_secret: str | None = None) -> dict:
        """Start rclone's Google sign-in (read-only Drive access). rclone opens the browser itself and waits
        for Google's answer on 127.0.0.1:53682; the page polls status() until `connected`.

        Without a client, rclone's own shared Google client is used; Google caps how many new users it takes
        ("Error 403: rate_limit_exceeded", seen 2026-12-10). With the viewer's own OAuth client (a Desktop app
        client from their Google Cloud project) there is no shared cap. A new attempt ends a pending one."""
        if self.connected():
            return self.status()
        if not self.exe.is_file():
            raise DriveError("rclone is not installed: run Setup-WatchTracker.cmd (it fetches tools\\rclone)",
                             503, "no_rclone")
        args = ["scope=drive.readonly"]
        if client_id:
            if not re.fullmatch(r"[0-9A-Za-z_.-]{10,200}\.apps\.googleusercontent\.com", client_id):
                raise DriveError("that Client ID looks wrong: it ends with .apps.googleusercontent.com", 400, "bad_client")
            if not client_secret or not re.fullmatch(r"[0-9A-Za-z_-]{10,100}", client_secret):
                raise DriveError("the Client secret is missing or looks wrong (letters, digits, - and _)", 400,
                                 "bad_client")
            args += [f"client_id={client_id}", f"client_secret={client_secret}"]
        with self._lock:
            old = self._connect
        if old is not None and old.poll() is None:
            old.terminate()
            try:
                old.wait(5)
            except subprocess.TimeoutExpired:
                old.kill()
        if REMOTE in self._remotes():
            self._run("config", "delete", REMOTE, timeout=30)       # a half-made entry from a failed sign-in
        with self._lock:
            self.conf.parent.mkdir(parents=True, exist_ok=True)
            self._connect = subprocess.Popen(
                [str(self.exe), "config", "create", REMOTE, "drive", *args, "--config", str(self.conf)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
        log.info("my drive: sign-in started (rclone pid %s, %s client)", self._connect.pid,
                 "own" if client_id else "rclone's shared")
        return self.status()

    def reconnect(self) -> dict:
        """Sign in again with the client already saved (after Google ended the sign-in)."""
        if not self.connected():
            raise DriveError("Google Drive is not connected yet", 409, "drive_not_connected")
        with self._lock:
            if self._connect is not None and self._connect.poll() is None:
                return self.status()
            self._list = None
            self._connect = subprocess.Popen(
                [str(self.exe), "config", "reconnect", f"{REMOTE}:", "--auto-confirm", "--config", str(self.conf)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
        self.stop_serving()
        log.info("my drive: sign-in renewal started (rclone pid %s)", self._connect.pid)
        return self.status()

    def stop_serving(self) -> None:
        """The local server keeps the old token: end it, the next play starts it with the new one."""
        with self._lock:
            p, self._serve = self._serve, None
        if p is not None and p.poll() is None:
            p.terminate()

    def cancel(self) -> dict:
        """End a pending sign-in (e.g. Google refused it) and forget its half-made entry."""
        with self._lock:
            p, self._connect = self._connect, None
        if p is not None and p.poll() is None:
            p.terminate()
        if not self.connected() and REMOTE in self._remotes():
            self._run("config", "delete", REMOTE, timeout=30)
        return self.status()

    def _remotes(self) -> set[str]:
        try:
            return set(re.findall(r"^\[([^\]]+)\]", self.conf.read_text(encoding="utf-8"), re.M))
        except OSError:
            return set()

    def disconnect(self) -> dict:
        self.stop()
        if self.connected():
            self._run("config", "delete", REMOTE, timeout=30)
        with self._lock:
            self._list, self._ids, self._account = None, {}, None
        return self.status()

    def account(self) -> str | None:
        """The signed-in account's email, so the page can show which Google account this is."""
        if self._account or not self.connected():
            return self._account
        try:
            info = json.loads(self._run("config", "userinfo", f"{REMOTE}:", "--json", timeout=30) or "{}")
            self._account = info.get("Email") or info.get("email") or None
        except (DriveError, ValueError):
            pass
        return self._account

    # ------------------------------------------------------------ listing
    def _id(self, path: str) -> str:
        mac = hmac.new(self._secret, path.encode("utf-8"), hashlib.sha256).digest()[:15]
        return base64.urlsafe_b64encode(mac).decode()

    def files(self, *, fresh: bool = False) -> list[dict]:
        if not self.connected():
            raise DriveError("Google Drive is not connected yet", 409, "drive_not_connected")
        with self._lock:
            if not fresh and self._list and time.monotonic() - self._list[0] < LIST_TTL_S:
                return self._list[1]
        raw = json.loads(self._run("lsjson", f"{REMOTE}:", "-R", "--files-only", "--no-mimetype", "--fast-list",
                                   timeout=180) or "[]")
        out, ids = [], {}
        for f in raw:
            path = f.get("Path")
            if not isinstance(path, str) or os.path.splitext(path)[1].lower() not in VIDEO_EXTENSIONS:
                continue
            # Google's own file id: the same across restarts, renames and moves (the tracker keys plays by it)
            gid = f.get("ID")
            fid = gid if isinstance(gid, str) and re.fullmatch(r"[A-Za-z0-9_-]{10,64}", gid) else self._id(path)
            ids[fid] = path
            folder, _, name = path.rpartition("/")
            out.append({"file_id": fid, "name": name, "folder": folder, "size_bytes": f.get("Size"),
                        "modified": f.get("ModTime")})
        out.sort(key=lambda x: (x["folder"].lower(), x["name"].lower()))
        with self._lock:
            self._list, self._ids = (time.monotonic(), out), ids
        return out

    def path_of(self, file_id: str) -> str | None:
        with self._lock:
            return self._ids.get(file_id)

    def find(self, title: str, season: int, episode: int, year: int | None) -> list[dict]:
        return [f for f in self.files() if matches(f["name"], title, season, episode, year)]

    # ------------------------------------------------------------ serving
    def _state(self) -> dict:
        try:
            st = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(st.get("port"), int) and isinstance(st.get("prefix"), str) and len(st["prefix"]) >= 48:
                return st
        except (OSError, ValueError):
            pass
        st = {"port": _free_port(), "prefix": secrets.token_urlsafe(42)}
        self._save_state(st)
        return st

    def _save_state(self, st: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(st), encoding="utf-8")

    def _ready(self, st: dict) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{st['port']}/{st['prefix']}/", timeout=3) as r:  # noqa: S310
                return r.status == 200
        except OSError:
            return False

    def ensure_serving(self) -> dict:
        st = self._state()
        with self._lock:
            if self._serve is not None and self._serve.poll() is None:
                return st
            if not _port_free(st["port"]):
                # Something else took the port: a new one (resume points of earlier plays are keyed by the old).
                st["port"] = _free_port()
                self._save_state(st)
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            # A Drive file is read in ranges, so mpv can seek; nothing is cached on disk.
            self._serve = subprocess.Popen(
                [str(self.exe), "serve", "http", f"{REMOTE}:", "--addr", f"127.0.0.1:{st['port']}",
                 "--baseurl", f"/{st['prefix']}", "--read-only", "--vfs-cache-mode", "off",
                 "--dir-cache-time", "1m", "--config", str(self.conf),
                 "--log-file", str(self.log_file), "--log-level", "NOTICE"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
            proc = self._serve
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise DriveError("the local Drive server stopped at once (see logs\\rclone-serve.log)", 502,
                                 "drive_serve_failed")
            if self._ready(st):
                log.info("my drive: serving on 127.0.0.1:%s (rclone pid %s)", st["port"], proc.pid)
                return st
            time.sleep(0.3)
        raise DriveError("the local Drive server did not start in time", 504, "drive_serve_timeout")

    def url_of(self, path: str) -> str:
        st = self.ensure_serving()
        return f"http://127.0.0.1:{st['port']}/{st['prefix']}/" + urllib.parse.quote(path, safe="/")

    def stop(self) -> None:
        with self._lock:
            procs = [p for p in (self._serve, self._connect) if p is not None and p.poll() is None]
            self._serve = None
        for p in procs:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
