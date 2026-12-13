"""The shared place for watchtracker.sync: the app's own hidden folder in the viewer's Google Drive.

Scope `drive.appdata` only: this sign-in cannot see or change any file of the viewer's, just the folder Google
keeps for this app ("appDataFolder"). It is separate from My Drive's sign-in (rclone). The account is connected
once, on the PC; a phone gets the same sign-in by scanning a code (pair_code / pair), so nothing is typed there.

data\\sync\\account.json holds the OAuth client and the refresh token. It never leaves the device except in that
code, which is as good as the sign-in itself.
"""

from __future__ import annotations

import base64
import configparser
import email.utils
import hashlib
import html
import http.client
import json
import logging
import re
import secrets
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer

from .sync import SyncError, folder, read_json, write_json

log = logging.getLogger("watchtracker.sync")

SCOPE = "https://www.googleapis.com/auth/drive.appdata"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
TIMEOUT_S = 25
SIGN_IN_S = 300
PAIR_PREFIX = "WTSYNC1:"


def _context() -> ssl.SSLContext:
    try:
        import certifi                     # Android: Python has no system certificates
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _account_file(paths):
    return folder(paths) / "account.json"


def account(paths) -> dict | None:
    a = read_json(_account_file(paths))
    return a if all(a.get(k) for k in ("client_id", "client_secret", "refresh_token")) else None


def connected(paths) -> bool:
    return account(paths) is not None


def disconnect(paths) -> None:
    """Forget the sign-in on this device. What is in the Drive folder and every device's history stay."""
    for name in ("account.json", "status.json"):
        (folder(paths) / name).unlink(missing_ok=True)


def drive_client(paths) -> tuple[str, str] | None:
    """The viewer's own OAuth client, already entered for My Drive."""
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(paths.data / "rclone" / "rclone.conf", encoding="utf-8")
        s = cp["wtdrive"]
        return (s["client_id"], s["client_secret"]) if s.get("client_id") and s.get("client_secret") else None
    except (configparser.Error, KeyError, OSError):
        return None


def _request(url: str, *, method="GET", headers=None, data=None, into=None) -> tuple[bytes, dict]:
    """The answer's body and headers. `data` may be an open file; with `into` the body goes there, piece by piece."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S, context=_context()) as r:
            if into is None:
                return r.read(), dict(r.headers)
            into(r)
            return b"", dict(r.headers)
    except urllib.error.HTTPError as e:
        body = e.read(4000).decode("utf-8", "replace")
        if e.code in (400, 401) and "invalid_grant" in body:
            raise SyncError("Google ended the sync sign-in. Connect again on the PC, then scan the code on the "
                            "other devices. (A Google client in Testing mode ends it every 7 days.)",
                            "expired") from None
        if e.code in (429, 500, 502, 503, 504) or "ateLimitExceeded" in body:
            raise SyncError("Google Drive is busy; trying again shortly", "offline") from None
        try:
            err = json.loads(body).get("error")
            why = err.get("message") if isinstance(err, dict) else err
        except (ValueError, AttributeError):
            why = None
        raise SyncError(f"Google refused ({e.code}): {str(why or 'no reason given')[:300]}",
                        "unauthorized" if e.code == 401 else "refused") from None
    except (OSError, http.client.HTTPException) as e:                   # URLError, timeouts, resets, a cut answer
        raise SyncError(f"Google Drive cannot be reached ({getattr(e, 'reason', e)})", "offline") from None


class Drive:
    """list / read / write of the app folder. One instance per process; the access token is renewed here."""

    def __init__(self, acc: dict, request=None):
        self._acc, self._request = acc, request or _request
        self._token, self._until = None, 0.0
        self._ids: dict[str, str] = {}
        self.clock_skew_s: float | None = None        # this device's clock minus Google's

    def _bearer(self, fresh=False) -> str:
        if fresh or not self._token or time.monotonic() > self._until:
            body, _ = self._request(TOKEN, method="POST", data=urllib.parse.urlencode({
                "client_id": self._acc["client_id"], "client_secret": self._acc["client_secret"],
                "refresh_token": self._acc["refresh_token"], "grant_type": "refresh_token"}).encode())
            t = json.loads(body)
            self._token, self._until = t["access_token"], time.monotonic() + int(t.get("expires_in", 3600)) - 120
        return self._token

    def _call(self, url, *, method="GET", headers=None, data=None) -> bytes:
        for fresh in (False, True):
            try:
                body, h = self._request(url, method=method, data=data,
                                        headers={**(headers or {}), "Authorization": f"Bearer {self._bearer(fresh)}"})
            except SyncError as e:
                if e.code != "unauthorized" or fresh:
                    raise
                continue
            when = email.utils.parsedate_to_datetime(h["Date"]) if h.get("Date") else None
            if when is not None:
                self.clock_skew_s = time.time() - when.timestamp()
            return body
        raise AssertionError("unreachable")

    def list(self) -> dict[str, str]:
        found: dict[str, tuple] = {}
        spare = []
        page = None
        while True:
            q = {"spaces": "appDataFolder", "pageSize": "1000",
                 "fields": "nextPageToken,files(id,name,md5Checksum,modifiedTime)"}
            if page:
                q["pageToken"] = page
            d = json.loads(self._call(f"{FILES}?{urllib.parse.urlencode(q)}"))
            for f in d.get("files") or []:
                new = (f.get("modifiedTime") or "", f["id"], f.get("md5Checksum") or f["id"])
                old = found.get(f["name"])
                if old is not None:       # an upload whose answer was lost was made twice: the newest counts
                    spare.append(min(old, new)[1])
                    new = max(old, new)
                found[f["name"]] = new
            page = d.get("nextPageToken")
            if not page:
                break
        self._ids = {n: v[1] for n, v in found.items()}
        for fid in spare:
            try:
                self._call(f"{FILES}/{fid}", method="DELETE")
            except SyncError:
                pass
        return {n: v[2] for n, v in found.items()}

    def read(self, name: str) -> bytes:
        return self._call(f"{FILES}/{self._ids[name]}?alt=media")

    def write(self, name: str, data: bytes) -> None:
        fid = self._ids.get(name)
        if fid:
            self._call(f"{UPLOAD}/{fid}?uploadType=media", method="PATCH", data=data,
                       headers={"Content-Type": "application/gzip"})
            return
        mark = secrets.token_hex(16)
        meta = json.dumps({"name": name, "parents": ["appDataFolder"]}).encode()
        body = (f"--{mark}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
                + f"\r\n--{mark}\r\nContent-Type: application/gzip\r\n\r\n".encode() + data
                + f"\r\n--{mark}--".encode())
        r = json.loads(self._call(f"{UPLOAD}?uploadType=multipart&fields=id", method="POST", data=body,
                                  headers={"Content-Type": f"multipart/related; boundary={mark}"}))
        self._ids[name] = r["id"]

    def delete(self, name: str) -> None:
        self._call(f"{FILES}/{self._ids[name]}", method="DELETE")
        del self._ids[name]

    # ---- whole files, too large to hold in memory or to lose to one dropped connection (app_update)
    def send_file(self, name: str, path, kind: str) -> None:
        size = path.stat().st_size
        last = None
        for pause in (0, 3, 10):
            time.sleep(pause)
            _, h = self._request(f"{UPLOAD}?uploadType=resumable", method="POST",
                                 data=json.dumps({"name": name, "parents": ["appDataFolder"]}).encode(),
                                 headers={"Authorization": f"Bearer {self._bearer()}", "Content-Type": "application/json",
                                          "X-Upload-Content-Type": kind, "X-Upload-Content-Length": str(size)})
            where = next(v for k, v in h.items() if k.lower() == "location")
            try:
                with open(path, "rb") as f:
                    body, _ = self._request(where, method="PUT", data=f,
                                            headers={"Content-Length": str(size), "Content-Type": kind})
                self._ids[name] = json.loads(body)["id"]
                return
            except SyncError as e:
                if e.code != "offline":
                    raise
                last = e
        raise last

    def fetch_file(self, name: str, path, size: int, progress=None, parts: int = 4) -> None:
        """Into `path`, in `parts` pieces at the same time, each going on from what is already there. Drive waits
        4-12 s before it answers a request, and one connection of a phone got 0.2 MB/s (2026-12-13)."""
        step = -(-size // parts)
        files = [path.with_name(f"{path.name}.{i}") for i in range(parts)]
        have = [0] * parts

        def piece(i):
            def at(n):
                have[i] = n
                if progress:
                    progress(sum(have))
            self._fetch_range(name, files[i], i * step, min(size, (i + 1) * step) - i * step, at)
        self._bearer()                                # renewed once, not by every piece
        with ThreadPoolExecutor(parts) as pool:
            for job in [pool.submit(piece, i) for i in range(parts)]:
                job.result()
        with open(path, "wb") as out:
            for p in files:
                with open(p, "rb") as f:
                    shutil.copyfileobj(f, out, 1 << 20)
        for p in files:
            p.unlink()

    def _fetch_range(self, name: str, path, start: int, size: int, progress) -> None:
        last = None
        for pause in (0, 2, 5, 10, 20):
            time.sleep(pause)
            have = path.stat().st_size if path.exists() else 0
            if have > size:
                path.unlink()
                have = 0
            progress(have)
            if have == size:
                return

            def into(r):
                at = have
                if r.status != 206:
                    raise SyncError("Google Drive did not send the part that was asked for", "failed")
                with open(path, "ab") as f:
                    while chunk := r.read(1 << 16):
                        at += len(chunk)
                        if at > size:
                            raise SyncError("the file is larger than announced", "failed")
                        f.write(chunk)
                        progress(at)
            try:
                self._request(f"{FILES}/{self._ids[name]}?alt=media", into=into,
                              headers={"Authorization": f"Bearer {self._bearer()}",
                                       "Range": f"bytes={start + have}-{start + size - 1}"})
            except SyncError as e:
                if e.code != "offline":
                    raise
                last = e
                continue
            if path.stat().st_size == size:
                return
        raise last or SyncError("the download ended early; try again", "offline")


_cache: dict = {}


def transport(paths) -> Drive | None:
    a = account(paths)
    if a is None:
        return None
    if _cache.get("acc") != a:
        _cache.update(acc=a, drive=Drive(a))
    return _cache["drive"]


# ---------------------------------------------------------------------------- signing in (PC)

_flow_lock = threading.Lock()
_flow: dict = {}        # the newest attempt: {"state", "done", "error"}


def sign_in(paths, client_id: str | None = None, client_secret: str | None = None, *, on_done=None) -> str:
    """Start Google's sign-in; returns the address to open in a browser. Google answers to a one-time local
    address (127.0.0.1) that closes afterwards."""
    global _flow
    if client_id:
        if not re.fullmatch(r"[0-9A-Za-z_.-]{10,200}\.apps\.googleusercontent\.com", client_id):
            raise SyncError("that Client ID looks wrong: it ends with .apps.googleusercontent.com", "refused")
        if not re.fullmatch(r"[0-9A-Za-z_-]{10,100}", client_secret or ""):
            raise SyncError("the Client secret is missing or looks wrong", "refused")
    else:
        own = drive_client(paths)
        if own is None:
            raise SyncError("a Google client is needed: connect My Drive with your own Client ID first", "no_client")
        client_id, client_secret = own
    verifier = secrets.token_urlsafe(64)
    flow: dict = {"state": secrets.token_urlsafe(24), "done": False, "error": None}

    def finish(q: dict) -> str:
        if "code" not in q:
            raise SyncError(f"Google did not allow it ({q.get('error', 'no answer')})", "refused")
        body, _ = _request(TOKEN, method="POST", data=urllib.parse.urlencode({
            "client_id": client_id, "client_secret": client_secret, "code": q["code"], "code_verifier": verifier,
            "grant_type": "authorization_code", "redirect_uri": redirect}).encode())
        t = json.loads(body)
        if SCOPE not in (t.get("scope") or "").split() or not t.get("refresh_token"):
            raise SyncError("the permission for the app's own folder was not given", "refused")
        (folder(paths) / "status.json").unlink(missing_ok=True)
        write_json(_account_file(paths), {"client_id": client_id, "client_secret": client_secret,
                                          "refresh_token": t["refresh_token"]})
        log.info("sync: Google account connected")
        if on_done:
            on_done()
        return "Watch history sync is connected. You can close this tab."

    class Answer(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            if u.path != "/" or not secrets.compare_digest(q.get("state", "").encode(), flow["state"].encode()):
                self.send_error(404)
                return
            try:
                text = finish(q)
            except SyncError as e:
                flow["error"] = text = str(e)
            flow["done"] = True
            page = ("<!doctype html><meta charset=utf-8><title>Watch Tracker</title>"
                    f"<p style='font:18px system-ui;margin:3em'>{html.escape(text)}").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

    srv = HTTPServer(("127.0.0.1", 0), Answer)
    srv.timeout = 1
    redirect = f"http://127.0.0.1:{srv.server_port}/"

    def serve():
        end = time.monotonic() + SIGN_IN_S
        with srv:
            while not flow["done"] and _flow is flow and time.monotonic() < end:
                srv.handle_request()
        if not flow["done"]:
            flow.update(done=True, error="the sign-in was not finished in time")

    with _flow_lock:                                 # a new attempt ends the pending one
        _flow = flow
    threading.Thread(target=serve, name="sync-sign-in", daemon=True).start()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return AUTH + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "state": flow["state"], "code_challenge": challenge, "code_challenge_method": "S256",
        "access_type": "offline", "prompt": "consent"})


def flow_status() -> dict:
    return {"signing_in": bool(_flow) and not _flow["done"], "sign_in_error": _flow.get("error")}


# ---------------------------------------------------------------------------- a second device

def pair_code(paths) -> str:
    a = account(paths)
    if a is None:
        raise SyncError("connect Google Drive first", "not_connected")
    raw = json.dumps([a["client_id"], a["client_secret"], a["refresh_token"]], separators=(",", ":")).encode()
    return PAIR_PREFIX + base64.urlsafe_b64encode(zlib.compress(raw, 9)).rstrip(b"=").decode()


def pair(paths, code: str) -> None:
    """Use another device's sign-in, after checking that it works."""
    code = "".join((code or "").split())
    try:
        if not code.startswith(PAIR_PREFIX) or len(code) > 2000:
            raise ValueError
        b = code[len(PAIR_PREFIX):]
        raw = zlib.decompressobj().decompress(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)), 4000)
        cid, secret, refresh = json.loads(raw)
        if not all(isinstance(x, str) and 10 <= len(x) <= 1000 for x in (cid, secret, refresh)):
            raise ValueError
    except (ValueError, TypeError, zlib.error):
        raise SyncError("that is not a Watch Tracker sync code", "bad_code") from None
    acc = {"client_id": cid, "client_secret": secret, "refresh_token": refresh}
    Drive(acc).list()
    (folder(paths) / "status.json").unlink(missing_ok=True)
    write_json(_account_file(paths), acc)
    log.info("sync: paired with another device's sign-in")
