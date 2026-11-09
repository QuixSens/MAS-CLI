"""What a release's file really contains, read from its first megabytes with the bundled ffmpeg.

The sites' labels are often wrong (2026-11-06: a KMMovies "1080p WEB-DL H.265" was an H.264 Blu-ray
remux with DTS-HD MA; a "WEB-DL 264" was HEVC), so the title page can ask for the file's own
tracks before playing or downloading it. Only the start of the file is read: a Matroska or MP4
header lists every track there. HLS / DASH playlists are not files and are refused.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

HEAD_BYTES = 24 << 20
_STREAM = re.compile(r"Stream #\d+:\d+(?:\[[^\]]*\])?(?:\((\w+)\))?: (Video|Audio|Subtitle): (.+)")
_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+)")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class InspectError(Exception):
    pass


def fetch_head(url: str, headers: list, dest: Path) -> int:
    h = {k: v for k, v in headers}
    h.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
    h["Range"] = f"bytes=0-{HEAD_BYTES - 1}"
    req = urllib.request.Request(url, headers=h)
    got = 0
    with urllib.request.urlopen(req, timeout=40) as r, open(dest, "wb") as f:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if any(t in ctype for t in ("text/html", "application/json", "mpegurl", "dash+xml", "text/xml")):
            raise InspectError(f"the address is a {ctype or 'page'}, not a file")
        while got < HEAD_BYTES:        # a host that ignores Range sends the whole file: stop early
            chunk = r.read(min(1 << 20, HEAD_BYTES - got))
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
    return got


def parse(ffmpeg_output: str) -> dict:
    out = {"duration_s": None, "video": [], "audio": [], "subtitles": []}
    m = _DURATION.search(ffmpeg_output)
    if m:
        out["duration_s"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    for lang, kind, rest in _STREAM.findall(ffmpeg_output):
        rest = rest.strip()
        codec = rest.split(",")[0].strip()
        if kind == "Video":
            if "attached pic" in rest or "mjpeg" in codec or "png" in codec:
                continue
            size = re.search(r"(\d{3,5})x(\d{3,5})", rest)
            out["video"].append({"codec": codec, "width": int(size.group(1)) if size else None,
                                 "height": int(size.group(2)) if size else None,
                                 "hdr": bool(re.search(r"bt2020|smpte2084|arib-std-b67", rest))})
        elif kind == "Audio":
            parts = [x.strip() for x in rest.split(",")]   # "dts (dca) (DTS-HD MA), 48000 Hz, 5.1(side), s16p"
            out["audio"].append({"language": lang or None, "codec": codec,
                                 "channels": parts[2] if len(parts) > 2 else None})
        else:
            out["subtitles"].append({"language": lang or None, "codec": codec})
    return out


def inspect(ffmpeg: Path, url: str, headers: list) -> dict:
    with tempfile.TemporaryDirectory(prefix="wt-inspect-") as tmp:
        head = Path(tmp) / "head.bin"
        got = fetch_head(url, headers, head)
        if got < 64 << 10:
            raise InspectError("the host sent too little to read")
        p = subprocess.run([str(ffmpeg), "-hide_banner", "-i", str(head)], capture_output=True, timeout=60,
                           creationflags=NO_WINDOW)
        info = parse(p.stderr.decode("utf-8", "replace"))
    if not info["video"] and not info["audio"]:
        raise InspectError("ffmpeg found no video or audio in the start of the file")
    return info
