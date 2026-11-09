"""Offline stand-ins for the network edges of anime-sh, so its real pipeline
(provider manager, playback service, resolver chain, liveness probe,
de-obfuscating proxy, intro skip, auto-next, its own progress saves) runs
end to end against local files.

  * ObfuscatedHls: HLS episodes whose .ts segments are prefixed with a fake
    PNG header and served as image/png - what the CDNs the proxy exists for do.
  * FakeMetadata: AniList (get / search / trending / seasonal / schedule).
  * FakeProvider / FakeResolver: one provider entry per show, two episodes,
    streams flagged obfuscated, episode 1 with an intro to skip.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.helpers import FFMPEG, NO_WINDOW

PNG_DECOY = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(range(256)) * 2
INTRO = (2, 6)              # episode 1 skips 0:02 -> 0:06
EPISODE_SECONDS = 12


def make_hls(out: Path, seconds: int = EPISODE_SECONDS) -> None:
    """A short HLS rendition (2 s segments), then every segment disguised."""
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"testsrc2=size=160x90:rate=10:duration={seconds}", "-c:v", "libx264", "-preset",
                    "ultrafast", "-g", "10", "-pix_fmt", "yuv420p", "-f", "hls", "-hls_time", "2",
                    "-hls_list_size", "0", "-hls_segment_filename", str(out / "seg%03d.ts"), str(out / "index.m3u8")],
                   check=True, creationflags=NO_WINDOW)
    for ts in out.glob("*.ts"):
        ts.write_bytes(PNG_DECOY + ts.read_bytes())


class ObfuscatedHls:
    """Serves <root>/<show>/ep<n>/index.m3u8 with segments as image/png; logs every request."""

    def __init__(self, root: Path, shows: list[int], episodes=(1, 2)):
        self.root = root
        for aid in shows:
            for n in episodes:
                d = root / f"show{aid}" / f"ep{n}"
                if not (d / "index.m3u8").exists():
                    shutil.rmtree(d, ignore_errors=True)
                    make_hls(d)
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _serve(self, body: bool):
                rel = self.path.split("?")[0].lstrip("/")
                p = (outer.root / rel).resolve()
                outer.requests.append({"path": rel, "method": self.command, "referer": self.headers.get("Referer"),
                                       "ua": self.headers.get("User-Agent"), "range": self.headers.get("Range")})
                if not str(p).startswith(str(outer.root.resolve())) or not p.is_file():
                    self.send_error(404)
                    return
                data = p.read_bytes()
                ctype = "application/vnd.apple.mpegurl" if p.suffix == ".m3u8" else "image/png"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if body:
                    self.wfile.write(data)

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
                    pass                     # mpv / the proxy dropping a connection mid-segment is normal

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, aid: int, n: float) -> str:
        return f"{self.base}/show{aid}/ep{int(n)}/index.m3u8"

    def close(self):
        self.server.shutdown()


def _anime(aid: int, title: str):
    from anime_sh.domain.models import Anime, AnimeId, Format, Status, Title
    return Anime(id=AnimeId(anilist=aid), title=Title(romaji=title, english=title), format=Format.TV,
                 status=Status.FINISHED, episode_count=2, year=2020, duration_min=1, genres=("Test",),
                 synopsis=f"{title}: an offline test show.", cover_url=None)


class FakeMetadata:
    def __init__(self, shows: dict[int, str]):
        self.shows = shows

    async def get(self, id):
        from anime_sh.domain.errors import MetadataError
        if id.anilist not in self.shows:
            raise MetadataError(f"no anime {id.anilist}")
        return _anime(id.anilist, self.shows[id.anilist])

    async def search(self, query, *, limit=20):
        q = query.lower()
        return [_anime(a, t) for a, t in self.shows.items() if q in t.lower()][:limit]

    async def popular(self, *, limit=500):
        return [_anime(a, t) for a, t in self.shows.items()]

    async def trending(self, *, limit=30):
        return [_anime(a, t) for a, t in self.shows.items()][:limit]

    async def seasonal(self, season, year):
        return [_anime(a, t) for a, t in self.shows.items()]

    async def airing_schedule(self, start, end):
        from anime_sh.domain.models import AiringEvent
        when = datetime.now(timezone.utc) + timedelta(hours=5)
        return [AiringEvent(anime=_anime(a, t), episode=3, airing_at=when) for a, t in self.shows.items()]

    async def relations(self, id):
        return []

    async def aclose(self):
        pass


def _media_json(aid: int, title: str) -> dict:
    return {"id": aid, "idMal": None, "title": {"romaji": title, "english": title, "native": None}, "synonyms": [],
            "format": "TV", "status": "FINISHED", "episodes": 2, "season": "WINTER", "seasonYear": 2020,
            "genres": ["Test"], "description": f"{title}: an offline test show.",
            "coverImage": {"large": f"https://s4.anilist.co/file/cover/{aid}.jpg"},
            "bannerImage": f"https://s4.anilist.co/file/banner/{aid}.jpg", "duration": 1, "averageScore": 70,
            "popularity": 100 + aid % 7, "studios": {"nodes": []}, "nextAiringEpisode": None}


def anilist_transport(shows: dict[int, str]):
    """A fake sync AniList transport (watchweb.anilist) answering from SHOWS by operationName.
    `.calls` lists the operation names it was asked for."""
    calls: list[str] = []

    def transport(payload: dict) -> dict:
        op, v = payload["operationName"], payload.get("variables") or {}
        calls.append(op)
        media = [_media_json(a, t) for a, t in shows.items()]
        if op in ("Trending", "Seasonal"):
            data = {"Page": {"media": media}}
        elif op == "Search":
            q = (v.get("search") or "").lower()
            data = {"Page": {"media": [m for m in media if q in m["title"]["english"].lower()]}}
        elif op == "Airing":
            at = int(time.time()) + 5 * 3600
            data = {"Page": {"airingSchedules": [{"episode": 3, "airingAt": at, "media": m} for m in media]}}
        elif op == "Media":
            m = next((m for m in media if m["id"] == v.get("id")), None)
            data = {"Media": None if m is None else {**m, "relations": {"edges": []}}}
        elif op == "Covers":
            data = {"Page": {"media": [{"id": m["id"], "coverImage": m["coverImage"], "bannerImage": m["bannerImage"]}
                                       for m in media if m["id"] in (v.get("ids") or [])]}}
        else:
            raise AssertionError(f"unexpected AniList operation {op}")
        return {"data": data}
    transport.calls = calls
    return transport


class FakeProvider:
    name = "fakeprov"
    priority = 100
    api_version = 1

    def __init__(self, hls: ObfuscatedHls):
        self.hls = hls

    async def match(self, anime, audio):
        from anime_sh.domain.models import ProviderRef
        return ProviderRef(provider=self.name, anime_key=f"show{anime.id.anilist}", audio=audio, confidence=1.0)

    async def find_sources(self, anime, audio):
        from anime_sh.domain.models import SourceOption
        return [SourceOption(self.name, f"show{anime.id.anilist}", anime.title.preferred, 2, audio, 1.0)]

    async def episodes(self, ref, anime_id):
        from anime_sh.domain.models import Episode
        return [Episode(anime_id=anime_id, number=float(n), provider_ref=ref, episode_key=f"{ref.anime_key}-{n}")
                for n in (1, 2)]

    async def candidates(self, episode):
        from anime_sh.domain.models import StreamCandidate
        aid = int(episode.provider_ref.anime_key.removeprefix("show"))
        return [StreamCandidate(host="fakehost", url=self.hls.url(aid, episode.number), audio=episode.provider_ref.audio)]


class FakeResolver:
    name = "fakeres"
    api_version = 1

    def __init__(self, hls: ObfuscatedHls):
        self.hls = hls

    def handles(self, candidate):
        return candidate.host == "fakehost"

    async def resolve(self, candidate):
        from anime_sh.domain.models import Quality, SkipRange, SkipTimes, Stream, StreamKind
        ep1 = candidate.url.endswith("/ep1/index.m3u8")
        return [Stream(url=candidate.url, kind=StreamKind.HLS, quality=Quality.Q360,
                       headers={"Referer": self.hls.base + "/"},
                       skip_times=SkipTimes(op=SkipRange(*INTRO)) if ep1 else None, obfuscated=True)]


def container_factory(hls: ObfuscatedHls, shows: dict[int, str]):
    """anime-sh's real Container, with only the network edges replaced."""
    def build():
        from anime_sh.cli.container import build_container
        c = build_container()
        c.__dict__["metadata"] = FakeMetadata(shows)
        c.__dict__["providers"] = [FakeProvider(hls)]
        c.__dict__["resolvers"] = [FakeResolver(hls)]
        c.__dict__["skip_source"] = None       # the resolver ships the intro times
        c.__dict__["tracker"] = None           # no AniList account
        return c
    return build


__all__ = ["INTRO", "EPISODE_SECONDS", "ObfuscatedHls", "container_factory", "os"]
