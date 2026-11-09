"""Redaction of URLs before they are stored, logged or displayed.

Stream URLs routinely carry signed tokens, expiry signatures and session keys
in the query string, credentials in the authority, and secrets in fragments.
Only scheme, host, path and a short allowlist of content-identifying query
parameters are kept.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

KEEP_PARAMS = {"v", "list", "index", "id", "ep", "episode", "season", "s", "e"}
NETWORK_SCHEMES = {"http", "https", "rtmp", "rtsp", "ytdl", "hls", "ftp", "sftp"}

# Path segments that look like signed tokens (long base64/hex blobs).
_TOKENISH = re.compile(r"^[A-Za-z0-9_\-+=.~]{48,}$")


def locator_kind(locator: str | None) -> str:
    if not locator:
        return "other"
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*)://", locator)
    if m:
        scheme = m.group(1).lower()
        if scheme in NETWORK_SCHEMES:
            return "url"
        if scheme == "file":
            return "file"
        return "other"
    if re.match(r"^[A-Za-z]:[\\/]", locator) or locator.startswith(("\\\\", "/")):
        return "file"
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", locator) and not re.match(r"^[A-Za-z]:", locator):
        return "other"   # av://, dvd://, lavfi:..., etc.
    return "file"        # relative path


def sanitize_url(url: str) -> tuple[str, bool]:
    """Return (sanitized_url, anything_removed)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable-url>", True
    removed = False
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None
        removed = True
    if port:
        host = f"{host}:{port}"
    if parts.username or parts.password:
        removed = True
    kept = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k.lower() in KEEP_PARAMS:
            kept.append((k, v))
        else:
            removed = True
    if parts.fragment:
        removed = True
    segments = parts.path.split("/")
    clean_segments = []
    for seg in segments:
        if _TOKENISH.match(seg) and not re.search(r"\.(m3u8|mpd|mp4|mkv|webm|ts)$", seg, re.I):
            clean_segments.append("<redacted>")
            removed = True
        else:
            clean_segments.append(seg)
    path = "/".join(clean_segments)
    out = urlunsplit((parts.scheme.lower(), host.lower(), path, urlencode(kept), ""))
    return out, removed


def redact_text(text: str) -> str:
    """Redact every URL found inside free text (for logs and diagnostics)."""
    def repl(m):
        url = m.group(0)
        if url.split("://", 1)[0].lower() not in NETWORK_SCHEMES:
            return url
        return sanitize_url(url)[0]
    return re.sub(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"'<>]+", repl, text)
