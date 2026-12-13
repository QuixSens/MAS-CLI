"""The website's request envelope (pure ASGI middleware).

  * Host must be 127.0.0.1:<port> or localhost:<port> - blocks DNS rebinding.
  * /api/* needs a session cookie. Sessions are created only by /launch with a
    single-use token that the local launcher fetched with the launcher secret.
  * Anything but GET/HEAD on /api/* additionally needs Origin = this site,
    the header X-WT: 1 (a cross-site page cannot set it without a CORS
    preflight, which is never answered) and a JSON body under 64 KiB.
  * /_launcher/* is for the local launcher only: it needs the launcher secret
    from data\\run\\web.json and is never usable from a page.
  * Every response carries a strict CSP; API responses are not cached - except
    artwork (/api/v1/img, /api/v1/art), whose own cache-control the app sets
    (an image never changes under its URL, so cards must not refetch it).
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time

log = logging.getLogger("watchweb.security")

COOKIE = "wt_session"
SESSION_TTL_S = 12 * 3600
LAUNCH_TOKEN_TTL_S = 120
MAX_BODY = 64 * 1024
ART_PATHS = ("/api/v1/img/", "/api/v1/art/")
# frame-src: Letterboxd's documented ratings embed (film pages) and YouTube's player without cookies (trailers).
CSP = (b"default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self';"
       b" frame-src https://embed.letterboxd.com https://www.youtube-nocookie.com;"
       b" object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


class Sessions:
    def __init__(self):
        self.launcher_secret = secrets.token_urlsafe(32)
        self._tokens: dict[str, float] = {}
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()

    def new_launch_token(self) -> str:
        tok = secrets.token_urlsafe(32)
        with self._lock:
            now = time.time()
            self._tokens = {t: exp for t, exp in self._tokens.items() if exp > now}
            self._tokens[tok] = now + LAUNCH_TOKEN_TTL_S
        return tok

    def redeem(self, tok) -> str | None:
        """Single use: a launch token becomes a session id exactly once."""
        if not isinstance(tok, str) or not tok:
            return None
        with self._lock:
            exp = self._tokens.pop(tok, None)
            if exp is None or exp < time.time():
                return None
            sid = secrets.token_urlsafe(32)
            self._sessions[sid] = time.time() + SESSION_TTL_S
            return sid

    def valid(self, sid) -> bool:
        if not isinstance(sid, str) or not sid:
            return False
        with self._lock:
            exp = self._sessions.get(sid)
            if exp is None or exp < time.time():
                self._sessions.pop(sid, None)
                return False
            self._sessions[sid] = time.time() + SESSION_TTL_S     # sliding
            return True

    def launcher_ok(self, value) -> bool:
        return isinstance(value, str) and hmac.compare_digest(value, self.launcher_secret)


def _deny(status: int, code: str, message: str):
    body = json.dumps({"error": {"code": code, "message": message}}).encode()
    return [{"type": "http.response.start", "status": status,
             "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                         (b"content-security-policy", CSP), (b"cache-control", b"no-store")]},
            {"type": "http.response.body", "body": body}]


class Envelope:
    def __init__(self, app, *, port_ref, sessions: Sessions, on_request=None):
        self.app = app
        self.port_ref = port_ref            # callable -> current port
        self.sessions = sessions
        self.on_request = on_request

    def _hosts(self):
        p = self.port_ref()
        return {f"127.0.0.1:{p}", f"localhost:{p}"}, {f"http://127.0.0.1:{p}", f"http://localhost:{p}"}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return  # no websockets
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        hosts, origins = self._hosts()
        denial = None
        if headers.get("host") not in hosts:
            denial = (421, "bad_host", "requests must use the local address")
        elif path.startswith("/_launcher/"):
            if method != "POST" or not self.sessions.launcher_ok(headers.get("x-wt-launcher")):
                denial = (403, "forbidden", "launcher only")
        elif path.startswith("/api/"):
            cookie = _cookie(headers.get("cookie", ""), COOKIE)
            if not self.sessions.valid(cookie):
                denial = (401, "no_session", "open the website with Start-Web")
            elif method not in ("GET", "HEAD"):
                if headers.get("origin") not in origins:
                    denial = (403, "bad_origin", "cross-site request refused")
                elif headers.get("x-wt") != "1":
                    denial = (403, "missing_header", "request header X-WT is required")
                elif not headers.get("content-type", "").split(";")[0].strip() == "application/json":
                    denial = (415, "json_only", "send a JSON body")
                elif int(headers.get("content-length") or 0) > MAX_BODY:
                    denial = (413, "too_large", "request body too large")
        if denial:
            log.info("denied %s %s: %s (host=%r origin=%r)", method, path, denial[1], headers.get("host"),
                     headers.get("origin"))
            for msg in _deny(*denial):
                await send(msg)
            return
        if self.on_request and path.startswith("/api/"):
            self.on_request()

        received = 0

        async def limited_receive():
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > MAX_BODY:       # chunked bodies have no content-length
                    raise ValueError("body too large")
            return msg

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                h = [x for x in msg.get("headers", []) if x[0].lower() != b"content-security-policy"]
                h += [(b"content-security-policy", CSP), (b"x-content-type-options", b"nosniff"),
                      (b"referrer-policy", b"no-referrer"), (b"x-frame-options", b"DENY"),
                      (b"cross-origin-opener-policy", b"same-origin"),
                      (b"cross-origin-resource-policy", b"same-origin")]
                keep = path.startswith(ART_PATHS) and any(k[0].lower() == b"cache-control" for k in h)
                if (path.startswith("/api/") or path.startswith("/_launcher/") or path == "/launch") and not keep:
                    h = [x for x in h if x[0].lower() != b"cache-control"] + [(b"cache-control", b"no-store")]
                msg = {**msg, "headers": h}
            await send(msg)

        await self.app(scope, limited_receive, send_with_headers)


def _cookie(header: str, name: str) -> str | None:
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return None
