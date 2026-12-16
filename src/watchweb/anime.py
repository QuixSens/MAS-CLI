"""Anime through anime-sh's own services, in the website's process.

Catalog and metadata (discovery, details, relations, covers) come from AniList
directly (`anilist.py`): no anime-sh needed, one shared cache, batched covers.
anime-sh is still what runs for the rest: its composition root (`Container`),
fuzzy search ranking (AniList's own search is strict), provider fan-out and
source picker, resolvers, de-obfuscating proxy, and `PlaybackService.play_and_track`
with intro skipping, stream fallback and auto-next (it needs its own Anime
model, which it fetches through its own cached AniList client - also its
fallback for discovery while AniList is down). Nothing of its provider logic
is copied. The website adds:

  * jobs: one asyncio task per Play, with status events routed to the right
    job (a context variable - several can run at once);
  * the bundled mpv, by absolute path, wrapped only to observe it;
  * resume from the tracker: before a play, canonical progress for that one
    episode is written into anime-sh's own store (adapters.anime_sh.sync_back
    with only=...), and the start position handed to mpv is the tracker's
    resume point for every episode played, including auto-next;
  * opaque ids for provider sources, and artwork through `images`.

anime-sh keeps writing its own anime.db (history, its own progress) as it
always does; the tracker still records the session through the mpv script.
Environment for anime-sh is process-local and set before it is imported:
ANIME_SH_HOME (data\\apps\\anime-sh, shared with the TUI), downloads, caches.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import math
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from .anilist import (AniListError, aired_through, clean_synopsis, main_studio, preferred_title)

log = logging.getLogger("watchweb.anime")

MAX_ACTIVE = 3
PREPARED_TTL_S = 8 * 60             # a stream found ahead of Play is trusted this long
DEDUPE_S = 4.0
CURRENT_JOB: contextvars.ContextVar = contextvars.ContextVar("anime_job", default=None)


class AnimeUnavailable(Exception):
    pass


class AnimeError(Exception):
    def __init__(self, message: str, status: int = 502, code: str = "anime_error"):
        super().__init__(message)
        self.status, self.code = status, code


def anime_env(paths) -> dict:
    """What adapters.anime_sh.child_env gives the TUI, minus PATH (mpv is passed by path)."""
    return {
        "ANIME_SH_HOME": str(paths.apps_state / "anime-sh"),
        "ANIME_SH_DOWNLOADS__DIR": str(paths.downloads / "anime"),
        "XDG_CACHE_HOME": str(paths.cache),
    }


_FORMATS = {"TV", "MOVIE", "OVA", "ONA", "SPECIAL", "MUSIC"}      # anime-sh's Format, minus UNKNOWN (-> None)
_STATUSES = {"FINISHED", "RELEASING", "NOT_YET_RELEASED", "CANCELLED", "HIATUS"}
_SEASONS = {"WINTER", "SPRING", "SUMMER", "FALL"}


def current_season(today: date | None = None) -> tuple[str, int]:
    d = today or date.today()
    return ("WINTER", "SPRING", "SUMMER", "FALL")[(d.month - 1) // 3], d.year


# ---------------------------------------------------------------------------- player observation

class _ObservedHandle:
    """anime-sh's mpv handle, watched: PlaybackService still consumes every event."""

    def __init__(self, inner, job):
        self.inner, self.job = inner, job

    async def events(self):
        started = False
        last = 0.0
        async for ev in self.inner.events():
            if not started and ev.position_s > 0:
                started = True
                self.job.state = "playing"
                self.job.emit("playing", episode=self.job.episode, position_s=ev.position_s,
                              duration_s=ev.duration_s)
            if started and time.monotonic() - last >= 5:
                last = time.monotonic()
                self.job.emit("progress", episode=self.job.episode, position_s=ev.position_s,
                              duration_s=ev.duration_s, paused=ev.paused)
            if ev.eof:
                self.job.emit("player_exit", episode=self.job.episode, reason=ev.reason, position_s=ev.position_s)
            yield ev

    async def seek(self, seconds):
        self.job.emit("seek", episode=self.job.episode, to_s=seconds)
        await self.inner.seek(seconds)

    async def stop(self):
        await self.inner.stop()

    def quit(self):
        """Like closing the mpv window: anime-sh sees end-file and saves as usual."""
        send = getattr(self.inner, "_send", None)
        if send is None:
            raise RuntimeError("anime-sh's mpv handle has no command channel")
        # Off this thread: a player that does not respond holds the command until its time limit.
        threading.Thread(target=send, args=("quit",), daemon=True, name="anime-quit").start()


class _ObservedPlayer:
    """The bundled mpv (anime-sh's MpvPlayer), observed per job."""

    name = "mpv"

    def __init__(self, inner, resume_for, audio_language=None, supersede=None):
        self.inner = inner
        self.supersede = supersede            # (job) -> None, blocking: ends the website's earlier players
        self.resume_for = resume_for          # (anilist, episode) -> canonical start (s) or None
        self.audio_language = audio_language  # (anilist) -> the dub language chosen for the show, or None

    def available(self) -> bool:
        return self.inner.available()

    async def play(self, stream, *, title, start_s=0, context=None):
        job = CURRENT_JOB.get()
        if job is None:                        # not started by the website (e.g. a test of the raw service)
            return await self.inner.play(stream, title=title, start_s=start_s, context=context)
        ep = getattr(context, "episode", None)
        if ep is not None and ep != job.episode:
            job.emit("next_episode", episode=ep)
        job.episode = ep
        start = start_s
        if job._from_start_pending:
            start, job._from_start_pending = 0, False
        elif context is not None and context.anime_id.anilist is not None:
            canonical = await asyncio.to_thread(self.resume_for, context.anime_id.anilist, ep)
            if canonical is not None:
                start = int(round(canonical))
        # A dub carried as a track of one playlist: the language chosen for this show.
        if self.audio_language and context is not None and context.anime_id.anilist is not None \
                and (stream.audio_lang or "").startswith("en"):
            lang = await asyncio.to_thread(self.audio_language, context.anime_id.anilist)
            if lang:
                stream = replace(stream, audio_lang=lang)
        job.state = "launching"
        job.emit("launching", episode=ep, host=urlsplit(stream.url).hostname,
                 proxied=urlsplit(stream.url).hostname == "127.0.0.1", start_s=start,
                 anime_sh_start_s=start_s, provider=getattr(context, "provider", None))
        handle = await self.inner.play(stream, title=title, start_s=start, context=context)
        job.pid = handle._proc.pid if hasattr(handle, "_proc") else None
        if self.supersede is not None and job.pid is not None:
            threading.Thread(target=self.supersede, args=(job,), daemon=True, name="end-previous-player").start()
        job.start = float(start) if job.start in (None, 0.0) else job.start
        job.emit("launched", episode=ep, pid=job.pid)
        observed = _ObservedHandle(handle, job)
        job._handle = observed
        return observed


# ---------------------------------------------------------------------------- service

class AnimeService:
    player_host = None      # class default too: a service built without __init__ keeps the desktop (mpv) path

    def __init__(self, paths, cfg, jobs, images, *, tracker_states, resume_for, write_back,
                 container_factory=None, anilist=None, artwork=None, audio_language=None, player_host=None):
        self.player_host = player_host          # the TV's native player (tvplayer); None: the bundled mpv
        self.audio_language = audio_language
        self.paths, self.cfg, self.jobs, self.images = paths, cfg, jobs, images
        self.anilist, self.artwork = anilist, artwork
        self.tracker_states = tracker_states    # (anilist) -> {episode: state}   (sync, threadpool)
        self.resume_for = resume_for            # (anilist, episode) -> start | None (sync)
        self.write_back = write_back            # (anilist, episode) -> report     (sync)
        self.container_factory = container_factory
        self._c = None
        self._init_lock: asyncio.Lock | None = None
        self._sources: dict[str, object] = {}
        self._saved_env: dict[str, str | None] = {}
        env_dir = paths.root / "envs" / "anime-sh"
        # Android: anime_sh is importable from sys.path directly (no envsnime-sh folder)
        self.available = (env_dir / "anime_sh").is_dir() or os.environ.get("WATCHWEB_ANIME_SH_IMPORTABLE") == "1"
        self.reason = None if self.available else "anime-sh is not installed (envs\\anime-sh); run .\\Setup-WatchTracker.ps1"
        if self.available and (env_dir / "anime_sh").is_dir() and str(env_dir) not in sys.path:
            sys.path.append(str(env_dir))       # after envs\web: shared packages resolve to the web copies

    # ------------------------------------------------------------ container
    async def container(self):
        if not self.available:
            raise AnimeUnavailable(self.reason)
        if self._c is not None:
            return self._c
        if self._init_lock is None:
            self._init_lock = asyncio.Lock()
        async with self._init_lock:
            if self._c is not None:
                return self._c
            for k, v in anime_env(self.paths).items():
                self._saved_env.setdefault(k, os.environ.get(k))
                os.environ[k] = v
            if self.container_factory is not None:
                c = self.container_factory()
            else:
                from anime_sh.cli.container import build_container
                c = build_container()
            from anime_sh.infra.players import MpvPlayer
            if self.player_host is not None:       # the TV: the native player screen instead of mpv
                from .tvplayer import TvAnimePlayer
                inner = c.__dict__.get("player") or TvAnimePlayer(self.player_host)
            else:
                inner = c.__dict__.get("player") or MpvPlayer(binary=str(self.paths.mpv_exe),
                                                              extra_args=c.config.player.args)
            c.__dict__["player"] = _ObservedPlayer(inner, self.resume_for, self.audio_language,
                                                   None if self.player_host is not None else self.jobs.supersede)
            c.playback.set_on_event(self._on_status)
            self._c = c
            log.info("anime-sh ready (home %s)", os.environ["ANIME_SH_HOME"])
            return c

    @staticmethod
    def _on_status(message: str) -> None:
        job = CURRENT_JOB.get()
        if job is not None:
            job.emit("status", episode=job.episode, message=message)

    async def aclose(self):
        # Cancel open jobs and let each finish its own cleanup (anime-sh quits mpv
        # and saves its progress) before the container closes its databases.
        tasks = [j._task for j in self.jobs.active()
                 if j.kind == "anime" and j._task is not None and not j._task.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._c is not None:
            await self._c.aclose()
            self._c = None
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._saved_env.clear()

    # ------------------------------------------------------------ shaping
    def _remember_art(self, aid, cover, banner):
        if self.artwork is not None and aid is not None:
            self.artwork.remember(f"anilist:{aid}", cover, banner)

    def dto_raw(self, m: dict) -> dict:
        """The same shape as dto(), from a raw AniList media dict."""
        aid = m.get("id")
        cover, banner = (m.get("coverImage") or {}).get("large"), m.get("bannerImage")
        self._remember_art(aid, cover, banner)
        t = m.get("title") or {}
        fmt, status = m.get("format"), m.get("status")
        nxt = m.get("nextAiringEpisode") or {}
        return {
            "anilist": aid, "mal": m.get("idMal"), "title": preferred_title(m),
            "titles": {"romaji": t.get("romaji"), "english": t.get("english"), "native": t.get("native")},
            "format": fmt if fmt in _FORMATS else None, "status": status if status in _STATUSES else "UNKNOWN",
            "episodes": m.get("episodes"), "aired_through": aired_through(m),
            "season": m.get("season") if m.get("season") in _SEASONS else None, "year": m.get("seasonYear"),
            "genres": list(m.get("genres") or ()), "synopsis": clean_synopsis(m.get("description")),
            "score": m.get("averageScore"), "popularity": m.get("popularity"),
            "studio": main_studio(m.get("studios")), "duration_min": m.get("duration"),
            "cover": self.images.register(cover), "banner": self.images.register(banner),
            "next_airing_episode": nxt.get("episode"),
            "next_airing_at": int(nxt["airingAt"] * 1000) if nxt.get("airingAt") else None,
        }

    def dto(self, a) -> dict:
        fmt = getattr(a.format, "value", None)
        self._remember_art(a.id.anilist, a.cover_url, a.banner_url)
        return {
            "anilist": a.id.anilist, "mal": a.id.mal, "title": a.title.preferred,
            "titles": {"romaji": a.title.romaji, "english": a.title.english, "native": a.title.native},
            "format": None if fmt == "UNKNOWN" else fmt, "status": getattr(a.status, "value", None),
            "episodes": a.episode_count, "aired_through": a.aired_through(),
            "season": getattr(a.season, "value", None), "year": a.year, "genres": list(a.genres),
            "synopsis": a.synopsis, "score": a.average_score, "popularity": a.popularity, "studio": a.studio,
            "duration_min": a.duration_min, "cover": self.images.register(a.cover_url),
            "banner": self.images.register(a.banner_url), "next_airing_episode": a.next_airing_episode,
            "next_airing_at": int(a.next_airing_at.timestamp() * 1000) if a.next_airing_at else None,
        }

    @staticmethod
    def _audio(value):
        from anime_sh.domain.models import Audio
        return Audio.DUB if value == "dub" else Audio.SUB

    @staticmethod
    def _wrap(e):
        if isinstance(e, AniListError):
            return AnimeError(str(e), 502, "anilist_unavailable")
        try:
            from anime_sh.domain.errors import AnimeShError
        except ImportError:                  # anime-sh not installed: nothing of its to wrap
            return e
        if isinstance(e, AnimeShError):
            return AnimeError(str(e) or type(e).__name__, 502, type(e).__name__)
        return e

    async def _get(self, c, aid: int):
        """AniList first; when it cannot answer, anime-sh's own cached copy of the
        show (its library) - the same fallback `anime play anilist:<id>` uses."""
        from anime_sh.domain.models import AnimeId
        try:
            return await c.search.get(AnimeId(anilist=aid))
        except Exception as e:  # noqa: BLE001
            try:
                cached = await c.library.get_anime(AnimeId(anilist=aid))
            except Exception:  # noqa: BLE001
                cached = None
            if cached is not None:
                log.info("AniList unavailable (%s); using anime-sh's cached copy of %s", e, aid)
                return cached
            raise self._wrap(e) from None

    # ------------------------------------------------------------ discovery
    async def cached_art(self, aid: int):
        """(cover_url, banner_url) from anime-sh's own library copy of a show, or None."""
        if not self.available:
            return None
        try:
            from anime_sh.domain.models import AnimeId
            c = await self.container()
            a = await c.library.get_anime(AnimeId(anilist=aid))
            if a is None or not (a.cover_url or a.banner_url):
                return None
            return a.cover_url, a.banner_url
        except Exception as e:  # noqa: BLE001 - a fallback for a fallback
            log.debug("no cached art for %s: %s", aid, e)
            return None

    async def search(self, q: str, limit: int = 24) -> list[dict]:
        # anime-sh's search adds fuzzy matching and ranking AniList's strict word search lacks.
        if self.available:
            try:
                c = await self.container()
                return [self.dto(r.anime) for r in await c.search.search(q, limit=limit)]
            except Exception as e:  # noqa: BLE001 - fall back to AniList's own search below
                log.info("anime-sh search failed (%s); asking AniList directly", e)
        try:
            return [self.dto_raw(m) for m in await self.anilist.search(q, limit)]
        except AniListError as e:
            raise self._wrap(e) from None

    async def _discover_via_sh(self, which: str, season: str, year: int, start: date, end: date):
        """One discover section through anime-sh's metadata (its own stale disk cache); None if it cannot."""
        if not self.available:
            return None
        try:
            from anime_sh.domain.models import Season
            c = await self.container()
            if which == "trending":
                return await c.metadata.trending(limit=24)
            if which == "season":
                return await c.metadata.seasonal(Season(season), year)
            return await c.metadata.airing_schedule(start, end)
        except Exception as e:  # noqa: BLE001
            log.info("anime-sh fallback for %s failed: %r", which, e)
            return None

    async def discover(self) -> dict:
        season, year = current_season()
        start = date.today()                 # local midnight, as anime-sh cuts it (the user's own day)
        end = start + timedelta(days=7)
        ts = lambda d: int(datetime(d.year, d.month, d.day).astimezone().timestamp())  # noqa: E731
        trending, seasonal, airing = await asyncio.gather(
            self.anilist.trending(24), self.anilist.seasonal(season, year), self.anilist.airing(ts(start), ts(end)),
            return_exceptions=True)

        async def section(which, res, shape_raw, shape_sh):
            if isinstance(res, BaseException):
                log.info("discover section %s failed: %r", which, res)
                alt = await self._discover_via_sh(which, season, year, start, end)
                if alt is not None:
                    return {"items": shape_sh(alt), "error": None}
                return {"items": [], "error": str(self._wrap(res)) or type(res).__name__}
            return {"items": shape_raw(res), "error": None}
        t, s, a = await asyncio.gather(
            section("trending", trending, lambda xs: [self.dto_raw(m) for m in xs],
                    lambda xs: [self.dto(a) for a in xs]),
            section("season", seasonal,
                    lambda xs: [self.dto_raw(m) for m in sorted(xs, key=lambda m: -(m.get("popularity") or 0))[:30]],
                    lambda xs: [self.dto(a) for a in sorted(xs, key=lambda a: -(a.popularity or 0))[:30]]),
            section("airing", airing,
                    lambda xs: [{**self.dto_raw(e["media"]), "airing_episode": e["episode"],
                                 "airing_at": int(e["airingAt"] * 1000)}
                                for e in sorted(xs, key=lambda e: e["airingAt"])[:40]],
                    lambda xs: [{**self.dto(ev.anime), "airing_episode": ev.episode,
                                 "airing_at": int(ev.airing_at.timestamp() * 1000)}
                                for ev in sorted(xs, key=lambda ev: ev.airing_at)[:40]]))
        return {"trending": t, "season": {"name": season.title(), "year": year, **s}, "airing": a}

    async def detail(self, aid: int) -> dict:
        try:
            m = await self.anilist.media(aid)
        except AniListError as e:
            if not self.available:
                raise AnimeError(str(e), 404 if e.status == 404 else 502,
                                 "not_found" if e.status == 404 else "anilist_unavailable") from None
            return await self._detail_via_sh(aid)
        out = self.dto_raw(m)
        edges = ((m.get("relations") or {}).get("edges")) or []
        out["relations"] = [{"relation": e.get("relationType") or "RELATED", **self.dto_raw(e["node"])}
                            for e in edges if (e.get("node") or {}).get("type") == "ANIME"
                            and e["node"].get("id") is not None][:12]
        out["tracker"] = await asyncio.to_thread(self.tracker_states, aid)
        out["audio"] = dict(zip(("preferred", "why"), await self.preferred_audio(aid)))
        return out

    async def _detail_via_sh(self, aid: int) -> dict:
        """AniList cannot answer: anime-sh's cached copy of the show, and its cached relations."""
        c = await self.container()
        a = await self._get(c, aid)
        out = self.dto(a)
        try:
            rel = await c.metadata.relations(a.id)
            out["relations"] = [{"relation": kind, **self.dto(r)} for kind, r in rel][:12]
        except Exception as e:  # noqa: BLE001 - relations are decoration
            log.debug("relations failed: %s", e)
            out["relations"] = []
        out["tracker"] = await asyncio.to_thread(self.tracker_states, aid)
        out["audio"] = dict(zip(("preferred", "why"), await self.preferred_audio(aid)))
        return out

    async def preferred_audio(self, aid: int) -> tuple[str, str]:
        """("sub" | "dub", why) to open or resume a show in when nobody chose.

        anime-sh remembers which provider entry actually played a show and in
        which audio (provider_map, newest first), whichever app started it -- so
        the newest is the language the user last *watched* it in, not merely
        asked for. Without one, anime-sh's own default (`playback.audio`).
        """
        if not self.available:
            return "sub", "default"
        try:
            from anime_sh.domain.models import Audio, AnimeId
            c = await self.container()
            lookup = getattr(c.library, "verified_mappings", None)
            known = await lookup(AnimeId(anilist=aid)) if lookup is not None else []
            if known:
                return ("dub" if known[0].audio is Audio.DUB else "sub"), "last_played"
            configured = str(getattr(c.config.playback, "audio", "sub") or "sub").lower()
            return ("dub" if configured == "dub" else "sub"), "default"
        except Exception as e:  # noqa: BLE001 - a preference must never block playback
            log.info("preferred audio for %s unavailable: %s", aid, e)
            return "sub", "default"

    async def sources(self, aid: int, audio: str) -> dict:
        from anime_sh.app.providers import fits_season
        c = await self.container()
        a = await self._get(c, aid)
        report: dict = {}
        try:
            opts = await c.playback.list_sources(a, audio=self._audio(audio), report=report)
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e) from None
        out = []
        for o in opts:
            sid = hashlib.sha256(f"{aid}|{o.provider}|{o.anime_key}|{o.audio}".encode()).hexdigest()[:16]
            self._sources[sid] = (aid, o)
            out.append({"id": sid, "provider": o.provider, "title": o.title, "episodes": o.episode_count,
                        "audio": getattr(o.audio, "value", str(o.audio)).lower(), "confidence": round(o.confidence, 2),
                        "season_ok": fits_season(a, o)})
        return {"items": out, "providers": [{"name": n, **note} for n, note in report.items()]}

    async def audio_tracks(self, aid: int) -> list[dict]:
        """The audio languages of a source that carries several in one stream, once the source list
        has found one. Optional: a failure only means the page offers no choice."""
        hit = next(((o.provider, o.anime_key) for a, o in self._sources.values()
                    if a == aid and o.provider == "anizone"), None)
        if hit is None:
            return []
        c = await self.container()
        provider = next((p for p in c.provider_manager.providers if p.name == hit[0]), None)
        if provider is None:
            return []
        try:
            return await asyncio.wait_for(provider.audio_tracks(hit[1]), 15)
        except Exception as e:  # noqa: BLE001
            log.info("audio tracks for %s unavailable: %s", aid, type(e).__name__)
            return []

    def _source(self, aid: int, sid):
        if sid is None:
            return None
        hit = self._sources.get(sid)
        if hit is None or hit[0] != aid:
            raise AnimeError("unknown source; open the source list again", 404, "unknown_source")
        return hit[1]

    async def episodes(self, aid: int, audio: str, sid=None) -> dict:
        c = await self.container()
        a = await self._get(c, aid)
        source = self._source(aid, sid)
        t0 = time.perf_counter()
        try:
            nums = await c.playback.available_episodes(a, audio=self._audio(audio), source=source)
            error = None
        except Exception as e:  # noqa: BLE001 - the grid still shows planned episodes and history
            nums, error = [], str(self._wrap(e))
        return {"available": nums, "planned": a.episode_count, "aired_through": a.aired_through(),
                "tracker": await asyncio.to_thread(self.tracker_states, aid), "error": error,
                "ms": round((time.perf_counter() - t0) * 1000)}

    # ------------------------------------------------------------ playback
    async def play(self, aid: int, episode: float, *, audio: str = "sub", sid=None, from_start: bool = False,
                   label: str | None = None):
        await self.container()
        source = self._source(aid, sid)
        for j in self.jobs.active():
            if j.kind == "anime" and j.target.get("anime", {}).get("anilist") == aid and \
                    j.target["anime"].get("episode") == episode and (time.time() - j.created_at < DEDUPE_S
                                                                       or j.state == "resolving"):
                return j                         # a double click is one request
        if sum(1 for j in self.jobs.active() if j.kind == "anime") >= MAX_ACTIVE:
            raise AnimeError(f"{MAX_ACTIVE} anime players are already starting or open", 409, "too_many")
        job = self.jobs.register(kind="anime", target={"anime": {"anilist": aid, "episode": episode, "audio": audio,
                                                                  **({"source": sid} if sid else {})}},
                                 label=label or f"AniList {aid} episode {episode:g}", start=0.0, state="resolving")
        job.episode = episode
        job._from_start_pending = from_start
        ctx = contextvars.copy_context()
        job._task = asyncio.get_running_loop().create_task(
            self._run(job, aid, episode, self._audio(audio), source, from_start), context=ctx)
        return job

    async def _run(self, job, aid, episode, audio, source, from_start):
        CURRENT_JOB.set(job)
        try:
            c = await self.container()
            job.emit("resolving", stage="metadata", episode=episode)
            anime = await self._get(c, aid)
            job.label = f"{anime.title.preferred}"
            if not from_start:
                report = await asyncio.to_thread(self.write_back, aid, episode)
                job.emit("resume_sync", episode=episode, updated=report.get("updated", 0),
                         note=report.get("note"), items=report.get("items", []))
            job.emit("resolving", stage="sources", episode=episode)
            self._ready_streams(c)
            await c.playback.play_and_track(anime, episode, audio=audio, source=source)
            if job.state != "cancelled":
                job.state = "ended"
                job.message = "stopped" if job._stopping else "finished"
                job.emit("done", episode=job.episode)
        except asyncio.CancelledError:
            job.state, job.message = "cancelled", "cancelled"
            job.emit("cancelled", episode=job.episode)
            raise
        except Exception as e:  # noqa: BLE001 - reported to the page, logged here
            err = self._wrap(e)
            if not isinstance(err, AnimeError):
                log.exception("anime job %s failed", job.id)
            else:
                log.info("anime job %s (AniList %s ep %g, %s%s) failed: %s", job.id, aid, job.episode or episode,
                         getattr(audio, "value", audio), ", pinned source" if source else "", err)
            job.state, job.message = "failed", str(err) or type(e).__name__
            job.details = list(getattr(e, "details", None) or [])
            job.emit("failed", episode=job.episode, error=job.message)
            if self.player_host is not None:
                self.player_host.nothing_follows()

    async def prepare(self, aid: int, episode: float, *, audio: str = "sub", sid=None) -> dict:
        """The show's page is open: find the first stream of the episode Play would start, and hand it to that play.
        Held for a few minutes; a failure says nothing (Play looks again, and reports what is wrong then)."""
        c = await self.container()
        source = self._source(aid, sid)
        refs = [source.ref()] if source else None
        lang = self._audio(audio)
        ready = self._ready_streams(c)
        key = (aid, float(episode), str(lang), bool(refs), str(refs))
        held = ready.get(key)
        if self.__dict__.get("_preparing") or (held and time.monotonic() - held[0] < PREPARED_TTL_S):
            return {"started": False}
        self._preparing = True
        try:
            anime = await self._get(c, aid)
            walk = self._walk(anime, float(episode), lang, refs, allow_local=True)
            try:
                async for item in walk:
                    ready[key] = (time.monotonic(), item)
                    break
            finally:
                await walk.aclose()
        except Exception as e:  # noqa: BLE001 - only a head start
            log.info("anime prepare %s ep %g: %s", aid, episode, e)
        finally:
            self._preparing = False
        return {"started": key in ready}

    def _ready_streams(self, c) -> dict:
        """Puts what was prepared in front of anime-sh's walk over sources (its own walk follows, should that stream
        not play). Done on the service instance, so the engine itself is unchanged."""
        if self.__dict__.get("_ready_for") is c.playback:
            return self._ready
        ready: dict = {}
        walk = c.playback._candidate_streams

        async def prepared_first(anime, episode_number, audio, refs=None, *, allow_local=False, report=None):
            aid = getattr(anime.id, "anilist", None)
            held = ready.pop((aid, float(episode_number), str(audio), bool(refs), str(refs)), None)
            first = held[1] if held and time.monotonic() - held[0] < PREPARED_TTL_S else None
            if first is not None:
                if report is not None:
                    report.seen_streams.add(first[1].url)
                yield first
            async for item in walk(anime, episode_number, audio, refs, allow_local=allow_local, report=report):
                yield item

        c.playback._candidate_streams = prepared_first
        self._ready_for, self._ready, self._walk = c.playback, ready, walk
        return ready

    def stop(self, job) -> str:
        job._stopping = True
        if job._handle is not None and job.state in ("launching", "playing"):
            job._handle.quit()
            return "quit sent to mpv"
        if job._task is not None and not job._task.done():
            job._task.cancel()
            return "cancelled before mpv started"
        return "not running"


def valid_episode(v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 < v <= 100000:
        raise ValueError("episode must be a positive number")
    return float(v)
