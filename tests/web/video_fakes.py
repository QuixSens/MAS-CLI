"""Offline fakes for the Movies & Series tests: a local "CDN" and a catalog.

Only the provider's *answers* are fake. The bridge is the real
moviebox-bridge.exe (MovieBox-TUI's library) with MOVIEBOX_BRIDGE_TEST_CATALOG
pointing at the catalog written here, so `play` runs MovieBox-TUI's real path:
seed state file, subtitle download, DASH sidecar proxy, player command with
MovieBox's own tracker options, detached mpv.

The server speaks HTTP/1.1 with byte ranges (mpv seeks in MP4 files) and logs
every request with its User-Agent, so a test can tell who fetched what: the
sidecar (reqwest) or mpv itself (Lavf).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.helpers import FFMPEG, MEDIA, NO_WINDOW, make_media

MOVIE = "9000000000000000001"          # MovieBox subject ids are digits
SHOW = "9000000000000000002"
SRT = """1
00:00:00,500 --> 00:00:30,000
Lantern Street subtitle line

2
00:00:30,500 --> 00:01:00,000
Second line
"""


def make_dash(out: Path, seconds: int = 60) -> Path:
    """A real DASH presentation (index.mpd + init/media segments), made once."""
    mpd = out / "index.mpd"
    if mpd.exists():
        return mpd
    tmp = out.with_name(out.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    src = make_media("dash-src.mp4", seconds)
    # ffmpeg's default segment names (init-stream0.m4s, chunk-stream0-00001.m4s), as on MovieBox's CDN.
    # Run inside the output folder: the dash muxer writes segments relative to the working directory.
    subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                    "-map", "0:v", "-map", "0:a", "-c", "copy", "-f", "dash", "-seg_duration", "2",
                    "-use_template", "1", "-use_timeline", "0", "index.mpd"],
                   check=True, creationflags=NO_WINDOW, cwd=str(tmp))
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    return mpd


def make_mp4(name: str, seconds: int) -> Path:
    src = make_media(name.replace(".mp4", ".src.mp4"), seconds)
    out = MEDIA / name
    if not out.exists():
        part = out.with_name(out.stem + ".part.mp4")
        subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-c", "copy",
                        "-movflags", "+faststart", str(part)], check=True, creationflags=NO_WINDOW)
        part.replace(out)
    return out


class FakeCdn:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        make_dash(root / "dash" / "night")
        for name, secs in (("night-720.mp4", 60), ("lantern-s1e1.mp4", 45), ("lantern-s1e2.mp4", 45)):
            dest = root / "files" / name
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(make_mp4(name, secs), dest)
        (root / "subs").mkdir(exist_ok=True)
        (root / "subs" / "lantern-s1e2.en.srt").write_text(SRT, encoding="utf-8")
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _serve(self, body: bool):
                rel = self.path.split("?")[0].lstrip("/")
                p = (outer.root / rel).resolve()
                outer.requests.append({"path": rel, "method": self.command, "ua": self.headers.get("User-Agent") or "",
                                       "range": self.headers.get("Range")})
                if not str(p).startswith(str(outer.root.resolve())) or not p.is_file():
                    self.send_error(404)
                    return
                data = p.read_bytes()
                ctype = {".mpd": "application/dash+xml", ".m4s": "video/iso.segment", ".mp4": "video/mp4",
                         ".srt": "application/x-subrip"}.get(p.suffix, "application/octet-stream")
                start, end = 0, len(data) - 1
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    a, _, b = rng[6:].split(",")[0].partition("-")
                    start = int(a) if a else max(0, len(data) - int(b))
                    end = min(int(b), len(data) - 1) if a and b else len(data) - 1
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                if body:
                    self.wfile.write(data[start:end + 1])

            def do_GET(self):
                try:
                    self._serve(True)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def do_HEAD(self):
                self._serve(False)

            def handle(self):
                try:
                    super().handle()
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def hits(self, prefix: str) -> list[dict]:
        return [r for r in self.requests if r["path"].startswith(prefix)]

    def close(self):
        self.server.shutdown()


def _details(subject, title, kind, year, seasons=()):
    return {"id": {"provider": "moviebox", "value": subject}, "title": title, "media_type": kind, "year": year,
            "description": f"{title}, a test title.", "tagline": None, "imdb_rating": "7.1", "director": None,
            "stars": None, "prints": None, "audios": None, "poster_url": None, "duration": None,
            "genres": ["Drama"], "dubs": [],
            "seasons": [{"number": s, "episodes": [{"season": s, "number": e, "title": f"Episode {e}", "overview": None}
                                                   for e in range(1, n + 1)]} for s, n in seasons]}


def _release(filename, quality, url, *, resource_id=None, season=None, episode=None, size=None, codec="h264"):
    return {"provider": "moviebox", "filename": filename, "quality": quality, "codec": codec, "language": None,
            "size_bytes": size, "season": season, "episode": episode, "resource_id": resource_id,
            "mirrors": [{"label": "MovieBox", "resolver_url": url, "headers": [["Referer", "https://moviebox.test/"]],
                         "direct_file": True}]}


def write_catalog(path: Path, cdn: FakeCdn) -> Path:
    b = cdn.base
    item = lambda subject, title, kind, year, seasons=None: {  # noqa: E731
        "id": {"provider": "moviebox", "value": subject}, "title": title, "media_type": kind, "year": year,
        "poster_url": None, "season_count": seasons}
    catalog = {
        "home": [item(MOVIE, "Night Harbor", "movie", "2021"), item(SHOW, "Lantern Street", "series", "2019", 1)],
        "search": [item(MOVIE, "Night Harbor", "movie", "2021"), item(SHOW, "Lantern Street", "series", "2019", 1),
                   item(SHOW, "Lantern Street S1", "series", "2019", 1)],
        "metrics": {MOVIE: {"trending": 1.0, "rating": 7.1, "recent_rating": 7.1, "popularity": 10.0}},
        "details": {f"moviebox|{MOVIE}": _details(MOVIE, "Night Harbor", "movie", "2021"),
                    f"moviebox|{SHOW}": _details(SHOW, "Lantern Street", "series", "2019", [(1, 2)])},
        "releases": {
            f"moviebox|{MOVIE}|0|0": [
                _release("Night.Harbor.2021.1080p.DASH", "1080p", f"{b}/dash/night/index.mpd", size=1_200_000_000,
                         codec="h265"),
                _release("Night.Harbor.2021.720p.mp4", "720p", f"{b}/files/night-720.mp4", resource_id="res-night",
                         size=700_000_000)],
            f"moviebox|{SHOW}|1|1": [_release("Lantern.Street.S01E01.720p.mp4", "720p", f"{b}/files/lantern-s1e1.mp4",
                                              resource_id="res-l1", season=1, episode=1)],
            f"moviebox|{SHOW}|1|2": [_release("Lantern.Street.S01E02.720p.mp4", "720p", f"{b}/files/lantern-s1e2.mp4",
                                              resource_id="res-l2", season=1, episode=2)],
        },
        "captions": {f"moviebox|{SHOW}|1|2": [{"name": "English", "url": f"{b}/subs/lantern-s1e2.en.srt"}]},
        # The bridge reports this listing as partial (a hub site that skipped a page): the page asks again.
        "incomplete": {f"moviebox|{SHOW}|1|2": "1 page(s) could not be read"},
    }
    path.write_text(json.dumps(catalog, indent=1), encoding="utf-8")
    return path
