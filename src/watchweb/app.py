"""The website's HTTP application.

Reads use query-only SQLite connections; the few writes (watchlist, manual
"watched" marks) call the tracker's library functions, which run in their
own transactions. Playback is started only through watchtracker.actions /
watchtracker.launch for a file the server resolves itself - a request names a
media id or a file id from a library scan, never a path, URL or option.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import itertools
import json
import logging
import os
import re
import sqlite3
import threading
import time
import webbrowser
from contextlib import closing
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from watchtracker import actions, app_update, choices, daemon, launch, player_ctl, sync, sync_drive
from watchtracker import identity as ident_mod
from watchtracker import library as lib
from watchtracker import works as works_mod
from watchtracker.db import connect, schema_version, transaction
from watchtracker.identity import display_label, durations_compatible
from watchtracker.model import resume_target
from watchtracker.winproc import mpv_instance_alive
from watchtracker.works import Title, Works, provider_of as key_provider, same_work

from . import __version__, views
from .anilist import AniList, AniListError
from .anime import AnimeError, AnimeService, AnimeUnavailable, valid_episode
from .animeinfo import AnimeInfo
from .artwork import Artwork
from .images import POSTER, THUMB, WIDE, Images
from .jobs import Jobs
from .localmedia import LocalIndex, PlayPathError, check_play_path, tracker_state, VIDEO_EXTENSIONS
from .catalog import Catalog, CatalogError, next_out
from .metadata import Keys, MetadataError, MetadataService
from .mydrive import DriveError, MyDrive
from .olamovies import OlaError, OlaMovies
from .moviebox import set_line_store as moviebox_line_store
from .moviebox import PROVIDER_ERROR, PROVIDER_LABEL, PROVIDERS as VIDEO_PROVIDERS, VideoError, VideoService, identity_key, parse_key, valid_subject
from .security import COOKIE, SESSION_TTL_S, Envelope, Sessions
from .settings import SettingsError, WebSettings
from .thumbs import Frames
from .youtube import Unavailable as YouTubeUnavailable, YouTube, valid_list, valid_video

# How long a work whose identification found nothing (or two candidates) waits before it is tried again.
IDENTIFY_RETRY_S = {"none": 7 * 86400, "ambiguous": 7 * 86400, "error": 3600}
JPEG = {"Cache-Control": "private, max-age=86400"}

log = logging.getLogger("watchweb.app")
WARM_TITLES = 3       # how many of Continue Watching are made ready ahead
WARM_AGAIN_S = 5 * 60

# Artwork never changes under its URL (the token is a hash of the source URL): let the browser keep it.
IMAGE_CACHE = {"Cache-Control": "private, max-age=604800"}

# "#/page", "#/page/<id>", or a Movies & Series title page (provider + percent-encoded id).
_NEXT_ROUTE = re.compile(r"#/[a-z]{1,20}(/[0-9]{1,12})?|#/title\?p=(moviebox|fourkhdhub|hdhub4u|moviesdrive|movies4u|dudefilms|kmmovies|vegamovies|rogmovies|zinkmovies|cinevood)&s=[A-Za-z0-9%._~-]{1,200}")


class BadRequest(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_request", **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra


def _obj(body, allowed: set[str], required: set[str] = frozenset()) -> dict:
    if not isinstance(body, dict):
        raise BadRequest("the request body must be a JSON object")
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise BadRequest(f"unknown field(s): {', '.join(unknown)}")
    missing = sorted(required - set(body))
    if missing:
        raise BadRequest(f"missing field(s): {', '.join(missing)}")
    return body


def _int(v, name: str, lo: int = 1, hi: int = 2**53) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise BadRequest(f"{name} must be a whole number")
    return v


def _str(v, name: str, *, max_len: int, required: bool = True) -> str | None:
    if v is None and not required:
        return None
    if not isinstance(v, str) or (required and not v.strip()) or len(v) > max_len or "\0" in v:
        raise BadRequest(f"{name} must be text of at most {max_len} characters")
    return v.strip()


def _year(v) -> int | None:
    s = str(v or "")[:4]
    return int(s) if s.isdigit() else None


def _runtime_s(v) -> float | None:
    """A catalog runtime ("169m", "2h 49m", "1h") in seconds; None when it says nothing usable."""
    m = re.fullmatch(r"\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?\s*", str(v or ""), re.I)
    if not m or not (m.group(1) or m.group(2)):
        return None
    s = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60
    return float(s) if 0 < s < 24 * 3600 else None


def _q_int(request: Request, name: str, default: int, lo: int, hi: int) -> int:
    raw = request.query_params.get(name)
    if raw is None:
        return default
    try:
        v = int(raw)
    except ValueError:
        raise BadRequest(f"{name} must be a number") from None
    return max(lo, min(hi, v))


# Players the website starts carry this in their environment (and so in the tracker's records).
OWNER = "web"
AUDIO_LANG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?")
CATALOG_KEY = r"(?:tmdb:(?:movie|series)|trakt):\d{1,10}"      # a title of Movies / Series (Catalog item ids)


class WebApp:
    def __init__(self, paths, cfg, *, frontend_dir: Path | None, start_daemon: bool = True,
                 mpv_env: dict | None = None, mpv_extra_args: list | None = None, port: int = 0,
                 anime_container_factory=None, video_bridge_env: dict | None = None, video_exe=None,
                 anilist_transport=None, web_cache: Path | None = None, metadata_transport=None,
                 metadata_keys: Keys | None = None, ffmpeg: Path | None = None, player_host=None):
        self.paths, self.cfg = paths, cfg
        # The TV / phone (Android): a native player screen instead of mpv, and no local files / inspect; downloads
        # (to watch without a network) on the phone only.
        # Windows / desktop: no player host, and every code path below is the one it always was.
        android = os.environ.get("WATCHWEB_PLATFORM")
        if player_host is None and android in ("android-tv", "android-phone"):
            from .tvplayer import AndroidPlayerHost
            player_host = AndroidPlayerHost()
        self.player_host = player_host
        if player_host is not None:
            player_host.bind(paths)
        from .tvplayer import WebPlayerHost
        self.web_host = WebPlayerHost()           # the page's own YouTube frame, when our players cannot open a video
        self.web_host.bind(paths)
        self.platform = ("android-phone" if android == "android-phone" else "android-tv") if player_host is not None \
            else "desktop"
        on_tv = player_host is not None
        self.features = {"local": not on_tv, "downloads": self.platform != "android-tv", "inspect": not on_tv, "drive": not on_tv,
                         "stop_any": on_tv, "sync_connect": not on_tv,
                         "youtube": True,
                         # The TV is the family's: its history stays its own, never joined to a phone or computer.
                         "sync": self.platform != "android-tv"}
        code, _, name = os.environ.get("WATCHWEB_APP_VERSION", "").partition(" ")
        self.updater = app_update.Updater(paths, "phone", int(code), name) \
            if self.platform == "android-phone" and code.isdigit() and int(code) else None
        self.features["app_update"] = self.updater is not None
        self.port = port
        self._warming = None
        self._warmed_at = 0.0
        self.sessions = Sessions()
        self.settings = WebSettings(paths.data / "web" / "settings.json")
        moviebox_line_store(paths.data / "web" / "line.json")
        self.index = LocalIndex()
        self.start_daemon = start_daemon
        self._sync_check_at = 0.0
        self.last_request = time.time()
        self.started_at = time.time()
        self._works_cache = None           # (media table stamp, Works)
        self._works_lock = threading.Lock()
        self._art_inflight: dict[str, asyncio.Task] = {}
        self.should_exit = None            # set by the server: callable that stops it
        self.open_browser = webbrowser.open
        self.jobs = Jobs(paths, find_session=self._find_session, ensure_daemon=self._ensure_daemon,
                         mpv_env=mpv_env, mpv_extra_args=mpv_extra_args, find_failed=self._find_failed,
                         stop_others=None if on_tv else self._stop_others)
        self.single_player = True          # a new film ends the one the website started before (tests may turn it off)
        web_cache = web_cache or paths.cache / "web"        # artwork files + index (tests: a scratch folder)
        self.images = Images(web_cache / "img")
        self.anilist = AniList(anilist_transport)
        self.artwork = Artwork(web_cache / "artwork.json", self.images)
        views.ARTWORK["index"] = self.artwork
        # Film pages: metadata + ratings (keys optional: config\metadata.toml), frame previews of local files.
        self.metadata = MetadataService(web_cache / "meta", metadata_keys or Keys.load(paths.config_dir / "metadata.toml"),
                                        self.images, transport=metadata_transport)
        self.anime_info = AnimeInfo(self.anilist, self.metadata, self.images)      # anime pages' catalogue half
        # Discover (movies & series) from Trakt or TMDB; keys entered on the page live in data\web
        self.catalog = Catalog(self.metadata, paths.data / "web")
        self.frames = Frames(web_cache / "frames", ffmpeg or paths.root / "vendor" / "ffmpeg" / "ffmpeg.exe")
        self._identify_locks: dict[int, threading.Lock] = {}
        self.ola = OlaMovies(web_cache / "olamovies.json")      # OlaMovies files: links the browser opens
        self.drive = MyDrive(paths.root, paths.data, paths.logs)  # the viewer's own Google Drive, via rclone
        self.anime = AnimeService(paths, cfg, self.jobs, self.images, tracker_states=self._anime_states,
                                  resume_for=self._anime_resume, write_back=self._anime_write_back,
                                  container_factory=anime_container_factory, anilist=self.anilist,
                                  artwork=self.artwork, audio_language=self._audio_language, player_host=player_host)
        self.video = VideoService(paths, cfg, self.jobs, self.images, tracker_states=self._video_states,
                                  resume_for=self._video_resume, bridge_env=video_bridge_env, exe=video_exe,
                                  artwork=self.artwork, player_host=player_host)
        self.video.choices_for, self.video.record_choice = self._choices_for, self._record_choice
        self.video.session_eof = self._session_eof
        self.video.same_titles = self._same_video_titles
        self.youtube = YouTube(paths, cfg, self.jobs, self.images, self.ro, artwork=self.artwork, player_host=player_host,
                               web_host=self.web_host)     # played via yt-dlp in our players; YouTube's frame if that fails
        self.youtube.session_eof = self._session_eof
        routes = [
            Route("/launch", self.launch),
            Route("/_launcher/token", self.launcher_token, methods=["POST"]),
            Route("/_launcher/ping", self.launcher_ping, methods=["POST"]),
            Route("/_launcher/stop", self.launcher_stop, methods=["POST"]),
            Route("/api/v1/session", self.api(self.session_info)),
            Route("/api/v1/home", self.api(self.home)),
            Route("/api/v1/continue", self.api(self.continue_watching)),
            Route("/api/v1/history", self.api(self.history)),
            Route("/api/v1/sessions", self.api(self.session_list)),
            Route("/api/v1/stats", self.api(self.stats)),
            Route("/api/v1/search", self.api(self.search)),
            Route("/api/v1/media/{media_id:int}", self.api(self.media)),
            Route("/api/v1/media/{media_id:int}/watched", self.api(self.mark_watched, body=True), methods=["POST"]),
            Route("/api/v1/media/{media_id:int}/remove", self.api(self.remove_from_history, body=True),
                  methods=["POST"]),
            Route("/api/v1/media/{media_id:int}/note", self.api(self.media_note, body=True), methods=["POST"]),
            Route("/api/v1/works/{work_id:int}", self.api(self.work)),
            Route("/api/v1/works/{work_id:int}/metadata", self.api(self.work_metadata)),
            Route("/api/v1/works/{work_id:int}/completed", self.api(self.work_completed, body=True), methods=["POST"]),
            Route("/api/v1/works/{work_id:int}/split", self.api(self.work_split, body=True), methods=["POST"]),
            Route("/api/v1/frame/{media_id:int}", self.api(self.frame, feature="inspect")),
            Route("/api/v1/local/thumb/{file_id}", self.api(self.local_thumb, feature="local")),
            Route("/api/v1/local/register", self.api(self.local_register, body=True, feature="local"), methods=["POST"]),
            Route("/api/v1/watchlist", self.api(self.watchlist)),
            Route("/api/v1/watchlist", self.api(self.watchlist_add, body=True), methods=["POST"]),
            Route("/api/v1/watchlist/{entry_id:int}/remove", self.api(self.watchlist_remove, body=True),
                  methods=["POST"]),
            Route("/api/v1/local", self.api(self.local_overview, feature="local")),
            Route("/api/v1/local/files", self.api(self.local_files, feature="local")),
            Route("/api/v1/local/roots", self.api(self.local_add_root, body=True, feature="local"), methods=["POST"]),
            Route("/api/v1/local/roots/remove", self.api(self.local_remove_root, body=True, feature="local"), methods=["POST"]),
            Route("/api/v1/play", self.api(self.play, body=True), methods=["POST"]),
            Route("/api/v1/warm", self.api(self.warm, body=True), methods=["POST"]),
            Route("/api/v1/jobs/{job_id}", self.api(self.job)),
            Route("/api/v1/jobs/{job_id}/stop", self.api(self.job_stop, body=True), methods=["POST"]),
            Route("/api/v1/anime/status", self.api(self.anime_status)),
            Route("/api/v1/anime/search", self.api(self.anime_search)),
            Route("/api/v1/anime/discover", self.api(self.anime_discover)),
            Route("/api/v1/anime/{anilist:int}", self.api(self.anime_detail)),
            Route("/api/v1/anime/{anilist:int}/info", self.api(self.anime_info_page)),
            Route("/api/v1/anime/{anilist:int}/sources", self.api(self.anime_sources)),
            Route("/api/v1/anime/{anilist:int}/episodes", self.api(self.anime_episodes)),
            Route("/api/v1/anime/{anilist:int}/audio-tracks", self.api(self.anime_audio_tracks)),
            Route("/api/v1/anime/{anilist:int}/audio-language", self.api(self.anime_audio_language, body=True),
                  methods=["POST"]),
            Route("/api/v1/video/status", self.api(self.video_status)),
            Route("/api/v1/catalog", self.api(self.catalog_home)),
            Route("/api/v1/catalog/title", self.api(self.catalog_title)),
            Route("/api/v1/catalog/search", self.api(self.catalog_search)),
            Route("/api/v1/catalog/spotlight", self.api(self.catalog_spotlight)),
            Route("/api/v1/catalog/rows", self.api(self.catalog_rows)),
            Route("/api/v1/catalog/browse", self.api(self.catalog_browse)),
            Route("/api/v1/catalog/looks", self.api(self.catalog_looks)),
            Route("/api/v1/catalog/key", self.api(self.catalog_key, body=True), methods=["POST"]),
            Route("/api/v1/catalog/status", self.api(self.catalog_status)),
            Route("/api/v1/catalog/remove", self.api(self.catalog_remove, body=True), methods=["POST"]),
            Route("/api/v1/video/home", self.api(self.video_home)),
            Route("/api/v1/video/search", self.api(self.video_search)),
            Route("/api/v1/video/title", self.api(self.video_title)),
            Route("/api/v1/video/register", self.api(self.video_register, body=True), methods=["POST"]),
            Route("/api/v1/video/releases", self.api(self.video_releases)),
            Route("/api/v1/video/captions", self.api(self.video_captions)),
            Route("/api/v1/video/prepare", self.api(self.video_prepare, body=True), methods=["POST"]),
            Route("/api/v1/anime/prepare", self.api(self.anime_prepare, body=True), methods=["POST"]),
            Route("/api/v1/video/copies", self.api(self.video_copies)),
            Route("/api/v1/video/seasons", self.api(self.video_seasons)),
            Route("/api/v1/video/download", self.api(self.video_download, body=True, feature="downloads"), methods=["POST"]),
            Route("/api/v1/video/downloads", self.api(self.video_downloads, feature="downloads")),
            Route("/api/v1/video/inspect", self.api(self.video_inspect, feature="inspect")),
            Route("/api/v1/olamovies", self.api(self.olamovies_files)),
            Route("/api/v1/sync", self.api(self.sync_status)),
            Route("/api/v1/sync/connect", self.api(self.sync_connect, body=True, feature="sync_connect"), methods=["POST"]),
            Route("/api/v1/sync/code", self.api(self.sync_code, body=True, feature="sync"), methods=["POST"]),
            Route("/api/v1/sync/pair", self.api(self.sync_pair, body=True, feature="sync"), methods=["POST"]),
            Route("/api/v1/sync/now", self.api(self.sync_now, body=True, feature="sync"), methods=["POST"]),
            Route("/api/v1/sync/disconnect", self.api(self.sync_disconnect, body=True), methods=["POST"]),
            Route("/api/v1/app/update", self.api(self.app_update_status, feature="app_update")),
            Route("/api/v1/app/update/check", self.api(self.app_update_check, body=True, feature="app_update"), methods=["POST"]),
            Route("/api/v1/app/update/download", self.api(self.app_update_download, body=True, feature="app_update"), methods=["POST"]),
            Route("/api/v1/youtube/search", self.api(self.youtube_search, feature="youtube")),
            Route("/api/v1/youtube/show", self.api(self.youtube_show, feature="youtube")),
            Route("/api/v1/youtube/following", self.api(self.youtube_following, feature="youtube")),
            Route("/api/v1/youtube/follow", self.api(self.youtube_follow, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/embed/event", self.api(self.youtube_embed_event, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/settings", self.api(self.youtube_settings, feature="youtube")),
            Route("/api/v1/youtube/subscriptions", self.api(self.youtube_subscriptions, feature="youtube")),
            Route("/api/v1/youtube/channel", self.api(self.youtube_channel, feature="youtube")),
            Route("/api/v1/youtube/cookies", self.api(self.youtube_cookies, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/prefetch", self.api(self.youtube_prefetch, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/signin", self.api(self.youtube_signin, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/subscriptions/import", self.api(self.youtube_subs_import, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/subscriptions/add", self.api(self.youtube_subs_add, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/subscriptions/remove", self.api(self.youtube_subs_remove, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/youtube/settings", self.api(self.youtube_set_settings, body=True, feature="youtube"), methods=["POST"]),
            Route("/api/v1/drive", self.api(self.drive_status, feature="drive")),
            Route("/api/v1/drive/connect", self.api(self.drive_connect, body=True, feature="drive"), methods=["POST"]),
            Route("/api/v1/drive/disconnect", self.api(self.drive_disconnect, body=True, feature="drive"), methods=["POST"]),
            Route("/api/v1/drive/files", self.api(self.drive_files, feature="drive")),
            Route("/api/v1/drive/find", self.api(self.drive_find, feature="drive")),
            Route("/api/v1/drive/thumb/{file_id}", self.api(self.drive_thumb, feature="drive")),
            Route("/api/v1/drive/storage", self.api(self.drive_storage, feature="drive")),
            Route("/api/v1/drive/delete", self.api(self.drive_delete, body=True, feature="drive"), methods=["POST"]),
            Route("/api/v1/drive/allow-delete", self.api(self.drive_allow_delete, body=True, feature="drive"), methods=["POST"]),
            Route("/api/v1/drive/empty-trash", self.api(self.drive_empty_trash, body=True, feature="drive"), methods=["POST"]),
            Route("/api/v1/video/download/resume", self.api(self.video_download_resume, body=True, feature="downloads"), methods=["POST"]),
            Route("/api/v1/video/download/cancel", self.api(self.video_download_cancel, body=True, feature="downloads"), methods=["POST"]),
            Route("/api/v1/img/{token}", self.api(self.image)),
            Route("/api/v1/art/{media_id:int}", self.api(self.art)),
            Route("/api/v1/now-playing", self.api(self.now_playing)),
            Route("/api/v1/players/{session_id}/stop", self.api(self.player_stop, body=True), methods=["POST"]),
            Route("/api/v1/diagnostics", self.api(self.diagnostics)),
        ]
        if frontend_dir and (frontend_dir / "index.html").exists():
            routes.append(Mount("/", app=StaticFiles(directory=str(frontend_dir), html=True), name="ui"))
        else:
            routes.append(Route("/", self.no_frontend))
        views.ANIME_IN_WEB["enabled"] = self.anime.available
        views.VIDEO_IN_WEB["enabled"] = self.video.available
        views.DRIVE_IN_WEB["enabled"] = bool(self.features.get("drive"))
        views.YOUTUBE_IN_WEB["enabled"] = bool(self.features.get("youtube"))
        self.starlette = Starlette(routes=routes, exception_handlers={404: self.not_found, 405: self.not_allowed},
                                   lifespan=self._lifespan)
        self.asgi = Envelope(self.starlette, port_ref=lambda: self.port, sessions=self.sessions,
                             on_request=self._touch)

    # ------------------------------------------------------------ plumbing
    @contextlib.asynccontextmanager
    async def _lifespan(self, app):
        # Keep cache\web\img bounded (it only ever grew before); off the loop, never blocking startup.
        threading.Thread(target=self.images.prune, name="artwork-prune", daemon=True).start()
        if self.start_daemon:      # a tracker left running from before a code change records with old rules
            threading.Thread(target=daemon.restart_if_stale, args=(self.paths,), name="tracker-refresh",
                             daemon=True).start()
        if self.player_host is not None:
            from . import tvplayer
            loop = asyncio.get_running_loop()
            tvplayer.on_giveup = lambda: loop.call_soon_threadsafe(self._give_up)
        if self.features.get("youtube"):
            threading.Thread(target=lambda: self.youtube.repair_titles(self.rw), name="youtube-titles", daemon=True).start()
        if self.platform == "android-phone":
            self._continuing = asyncio.create_task(self.video.continue_downloads())
        try:
            yield
        finally:
            # anime-sh: stop open jobs, its proxy thread, HTTP clients and database handles.
            await self.anime.aclose()
            await self.video.aclose()          # the MovieBox bridge: shutdown, then kill after 5 s
            await self.images.aclose()
            await run_in_threadpool(self.artwork.flush)
            if self.player_host is not None:
                await self.player_host.aclose()      # open items end with "quit", the instance says bye
            await self.web_host.aclose()
            await run_in_threadpool(self.drive.stop)    # the local rclone server
            self.jobs.stop()

    def _touch(self):
        self.last_request = time.time()

    def ro(self):
        # Not mode=ro: a read-only open of a WAL database fails once the last
        # writer has closed it (its -shm file is gone). query_only makes SQLite
        # itself refuse any write on this connection.
        conn = connect(self.paths.db)
        conn.execute("PRAGMA query_only=ON")
        return closing(conn)

    def rw(self):
        return closing(connect(self.paths.db))

    def _ensure_daemon(self):
        if self.start_daemon:
            daemon.start_detached(self.paths)

    def _find_session(self, pid, since_ms):
        with self.ro() as c:
            r = c.execute("SELECT s.id FROM playback_session s JOIN player_instance i ON i.id = s.instance_id"
                          " WHERE i.pid = ? AND s.started_at >= ? AND s.first_play_at IS NOT NULL"
                          " ORDER BY s.started_at DESC LIMIT 1",
                          (pid, since_ms)).fetchone()
        return r[0] if r else None

    def _session_eof(self, session_id) -> bool | None:
        """Whether a playback session ran to the end of its file (None: the tracker has not closed it yet)."""
        with self.ro() as c:
            r = c.execute("SELECT reached_eof, ended_at FROM playback_session WHERE id = ?", (session_id,)).fetchone()
        if r is None or (not r[0] and r[1] is None):
            return None
        return bool(r[0])

    def _find_failed(self, pid, since_ms) -> bool:
        """Whether the tracker saw this player fail to open what it was given."""
        with self.ro() as c:
            return c.execute("SELECT 1 FROM playback_session s JOIN player_instance i ON i.id = s.instance_id"
                             " WHERE i.pid = ? AND s.started_at >= ? AND s.state = 'failed' LIMIT 1",
                             (pid, since_ms)).fetchone() is not None

    def _stop_others(self, job) -> None:
        """End every player the website started before `job`'s (blocking): the ones it has jobs for, and the ones
        an earlier run of the website left playing (owner 'web' in the tracker's records)."""
        if not self.single_player:
            return
        mine, done = {job.pid}, set()
        for other in self.jobs.active():
            if other is job or other.pid is None:
                continue
            if other.created_at > job.created_at:         # a newer request: its player stays
                mine.add(other.pid)
                continue
            other._stopping = True
            done.add(other.pid)
            r = self._end_player(other)
            log.info("job %s replaces job %s: player %s %s in %d ms", job.id, other.id, r.pid, r.how, r.ms)
        with self.ro() as c:
            rows = c.execute("SELECT id, pid, started_at, ipc_path FROM player_instance WHERE status = 'active'"
                             " AND owner = ? AND pid IS NOT NULL AND started_at < ?",
                             (OWNER, int(job.created_at * 1000))).fetchall()
        for row in rows:
            if row["pid"] in done or row["pid"] in mine or not mpv_instance_alive(row["pid"], row["started_at"]):
                continue
            r = player_ctl.stop_instance(row)
            log.info("job %s replaces an earlier player: %s %s in %d ms", job.id, row["pid"], r.how, r.ms)

    def _end_player(self, job):
        """Stop a job's player (blocking). anime-sh is told first, so that it does not roll on to the next episode."""
        pid = job.pid
        h = getattr(job._proc, "handle", None)
        if h is not None and h.host is self.web_host:     # the page's YouTube frame: its "pid" is this very server
            h.stop()
            return player_ctl.StopResult(pid or 0, "closed", 0)
        if job.kind == "anime" and job._handle is not None:
            job._handle.quit()
        with self.ro() as c:
            row = c.execute("SELECT pid, started_at, ipc_path FROM player_instance WHERE pid=? AND status='active'"
                            " ORDER BY started_at DESC LIMIT 1", (pid,)).fetchone()
        return player_ctl.stop_instance(row) if row else player_ctl.stop(pid)

    def _choice_keys(self, c, key: str, meta=None) -> list[str]:
        """The identity keys of one film / episode on every source known to hold the same work, its own first."""
        parts = parse_key(key)
        if parts is None:
            return [key]
        provider, subject, season, episode = parts
        tag = f":s{season}e{episode}" if season > 0 or episode > 0 else ""
        others = self._sibling_titles(c, identity_key(provider, subject, 0, 0), meta)
        return [key] + [other + tag for other, _ in others if parse_key(other)]

    def _choices_for(self, key: str, meta=None) -> list[dict]:
        with self.ro() as c:
            return choices.lookup(c, self._choice_keys(c, key, meta))

    def _record_choice(self, provider, subject, season, episode, release: dict, basis: str) -> bool:
        with self.rw() as c:
            return choices.record(c, identity_key=identity_key(provider, subject, season, episode), provider=provider,
                                  subject=subject, season=season, episode=episode, release=release, basis=basis)

    def _need(self, feature: str, what: str) -> None:
        """Desktop-only features answer 409 not_on_tv on the TV app."""
        if not self.features.get(feature, True):
            raise BadRequest(f"{what} is not available on the TV app", 409, "not_on_tv")

    def api(self, fn, body: bool = False, feature: str | None = None):
        async def endpoint(request: Request):
            resp = await answer(request)
            # 401 means one thing to the page: its session is gone ("Matinee was closed"). Only the request envelope
            # (security.py) says that; an outside service turning this PC away (Google Drive's sign-in ending, a
            # provider refusing) is a conflict the page shows in place, never a reason to close the whole app.
            if resp.status_code == 401:
                log.warning("%s %s answered 401; sent as 409 (401 is only for a missing session)",
                            request.method, request.url.path)
                resp.status_code = 409
            return resp

        async def answer(request: Request):
            try:
                if feature is not None:
                    self._need(feature, {"local": "Local media", "downloads": "Downloads",
                                         "inspect": "Inspect and frame previews",
                                         "drive": "My Drive"}.get(feature, feature))
                payload = None
                if body:
                    try:
                        payload = await request.json()
                    except ValueError:
                        raise BadRequest("the request body is not valid JSON") from None
                if inspect.iscoroutinefunction(fn):       # anime, video: on the event loop
                    result = await (fn(request, payload) if body else fn(request))
                else:                                      # sqlite work: off the event loop
                    result = await run_in_threadpool(fn, request, payload) if body else \
                        await run_in_threadpool(fn, request)
                if isinstance(result, Response):
                    return result
                if isinstance(result, tuple):
                    status, data = result
                    return JSONResponse(data, status_code=status)
                return JSONResponse(result)
            except BadRequest as e:
                return JSONResponse({"error": {"code": e.code, "message": str(e), **e.extra}}, status_code=e.status)
            except AnimeUnavailable as e:
                return JSONResponse({"error": {"code": "anime_unavailable", "message": str(e)}}, status_code=503)
            except (AnimeError, VideoError) as e:
                return JSONResponse({"error": {"code": e.code, "message": str(e)}}, status_code=e.status)
            except (lib.NotFound, KeyError):
                return JSONResponse({"error": {"code": "not_found", "message": "not found"}}, status_code=404)
            except sqlite3.OperationalError as e:
                log.warning("database busy: %s", e)
                return JSONResponse({"error": {"code": "busy", "message": "the database is busy, try again"}},
                                    status_code=503)
            except Exception:  # noqa: BLE001 - never leak a traceback to the page
                log.exception("%s %s failed", request.method, request.url.path)
                return JSONResponse({"error": {"code": "internal", "message": "something went wrong; see logs\\web.log"}},
                                    status_code=500)
        return endpoint

    async def not_found(self, request, exc):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": {"code": "not_found", "message": "not found"}}, status_code=404)
        return HTMLResponse("<!doctype html><title>Not found</title><p>Not found.</p>", status_code=404)

    async def not_allowed(self, request, exc):
        return JSONResponse({"error": {"code": "method_not_allowed", "message": "method not allowed"}}, status_code=405)

    async def no_frontend(self, request):
        return HTMLResponse("<!doctype html><meta charset=utf-8><title>Matinee</title>"
                            "<p>The website's frontend is not built yet. Run <code>.\\scripts\\Setup-Web.ps1</code>.</p>")

    # ------------------------------------------------------------ launcher + session
    async def launch(self, request: Request):
        sid = self.sessions.redeem(request.query_params.get("t"))
        if sid is None:
            return HTMLResponse("<!doctype html><meta charset=utf-8><title>Matinee</title>"
                                "<p>This link has expired or was already used. Start the website again with "
                                "<code>Start-Web</code>.</p>", status_code=403)
        # Optional in-app page to open: only a "#/..." route of this site, never a URL.
        nxt = request.query_params.get("next", "")
        target = "/" + nxt if _NEXT_ROUTE.fullmatch(nxt) else "/"
        resp = RedirectResponse(target, status_code=303)
        resp.set_cookie(COOKIE, sid, max_age=SESSION_TTL_S, httponly=True, samesite="strict", path="/")
        return resp

    async def launcher_token(self, request):
        return JSONResponse({"token": self.sessions.new_launch_token()})

    async def launcher_ping(self, request):
        return JSONResponse({"pid": os.getpid(), "port": self.port, "version": __version__})

    async def launcher_stop(self, request):
        if self.should_exit:
            self.should_exit()
        return JSONResponse({"stopping": True})

    def session_info(self, request):
        return {"ok": True, "version": __version__, "platform": self.platform, "features": dict(self.features)}

    # ------------------------------------------------------------ library
    def _items(self, c, rows):
        works = self._works(c)
        return [views.item(c, self.cfg, r, works) for r in rows]

    # The same film or show on MovieBox and 4KHDHub (or two dubs) is one *work*
    # (watchtracker.works): lists show it once - its most recently watched copy -
    # and say where else it was watched. Records themselves are never merged.
    def _works(self, c) -> Works:
        """The cross-provider grouping, rebuilt only when media rows change."""
        stamp = tuple(c.execute("SELECT COUNT(*), MAX(updated_at), MAX(id) FROM media").fetchone()) + \
            tuple(c.execute("SELECT COUNT(*), MAX(updated_at) FROM work").fetchone())
        with self._works_lock:
            if self._works_cache is None or self._works_cache[0] != stamp:
                self._works_cache = (stamp, Works.load(c))
            return self._works_cache[1]

    def _copies(self, c, works: Works, row, *, watched_only: bool = True) -> list[dict]:
        """The same film / episode recorded from the other sources of its work (with viewing on record,
        unless watched_only=False)."""
        r = dict(row)
        sid = r.get("parent_id") or r["id"]
        others = [m for m in works.members(sid) if m != sid]
        if not others:
            return []
        q = ",".join("?" * len(others))
        if r.get("kind") == "episode":
            rows = c.execute(
                "SELECT m.id, m.identity_key, mp.last_watched_at FROM media m LEFT JOIN media_progress mp"
                f" ON mp.media_id = m.id WHERE m.parent_id IN ({q}) AND m.kind = 'episode' AND m.merged_into IS NULL"
                " AND COALESCE(m.season_number, 0) = ? AND m.episode_number = ?",
                (*others, r.get("season_number") or 0, r.get("episode_number"))).fetchall()
        else:
            rows = c.execute("SELECT m.id, m.identity_key, mp.last_watched_at FROM media m LEFT JOIN media_progress mp"
                             f" ON mp.media_id = m.id WHERE m.id IN ({q})", others).fetchall()
        return [{"media_id": x["id"], "provider": key_provider(x["identity_key"]),
                 "origin": views.origin_of(x["identity_key"]), "label": display_label(c, x["id"]),
                 "last_watched_at": x["last_watched_at"]} for x in rows
                if x["last_watched_at"] is not None or not watched_only]

    def _grouped(self, c, rows, key, limit, *, aggregate=False) -> list[dict]:
        """One item per group, in the order of the rows (newest first, so the newest copy leads)."""
        works = self._works(c)
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(key(works, r), []).append(r)
        out = []
        for k, members in itertools.islice(groups.items(), limit):
            lead = dict(members[0])
            if aggregate and len(members) > 1:          # one film / episode from several sources: totals add up
                for f in ("total_active_seconds", "session_count", "completion_count"):
                    lead[f] = sum(m.get(f) or 0 for m in members)
                lead["watched"] = any(m.get("watched") for m in members)
            it = views.item(c, self.cfg, lead, works)
            it["group"], it["copies"] = k, self._copies(c, works, lead)
            out.append(it)
        return out

    @staticmethod
    def _show_key(works, r):
        return works.show_key(r)

    @staticmethod
    def _item_key(works, r):
        return works.item_key(r)

    def _resumable(self, c, limit) -> list[dict]:
        """lib.resumable minus what was finished later on another source's copy of the same film / episode
        (a file, MovieBox, 4KHDHub: the newest state of any copy wins, as in lib.work_progress)."""
        rows = lib.resumable(c, self.cfg, limit=limit)
        restart = self.cfg.tracking.resume_completed == "restart"
        works = self._works(c)
        newest: dict[str, tuple] = {}
        for x in c.execute("SELECT m.id, m.parent_id, m.kind, m.season_number, m.episode_number, mp.last_watched_at,"
                           " mp.resume_at, mp.last_completed_at, mp.latest_completed, mp.resume_source"
                           " FROM media m JOIN media_progress mp ON mp.media_id = m.id"
                           " WHERE m.merged_into IS NULL AND m.kind IN ('movie', 'episode')").fetchall():
            k = works.item_key(x)
            cand = (lib._state_at(x), bool(x["latest_completed"]), x["id"], x["resume_source"])
            if k.startswith("w") and (k not in newest or cand[:2] > newest[k][:2]):
                newest[k] = cand
        out = []
        for r in rows:
            n = newest.get(works.item_key(r))
            if n and n[2] != r["id"] and n[1] and n[0] > lib._state_at(r) and (restart or n[3] == "manual"):
                continue
            out.append(r)
        return out

    def home(self, request):
        with self.ro() as c:
            week = lib.stats(c, "week")
            total = lib.stats(c, "all")
            cont = self._grouped(c, self._resumable(c, 200), self._show_key, 12)
            # Recently watched leaves out what Continue watching already shows.
            shown = {i["group"] for i in cont}
            works = self._works(c)
            recent = [r for r in lib.history(c, self.cfg, limit=100) if works.show_key(r) not in shown]
            return {
                "now_playing": self._now_playing(c),
                "continue": cont,
                "up_next": self._up_next(c, shown),
                "recent": self._grouped(c, recent, self._show_key, 12),
                "watchlist": [self._wl(c, r) for r in lib.watchlist_list(c)][:12],
                "week": {k: week[k] for k in ("viewing_seconds", "sessions", "completions", "distinct_titles")},
                "totals": {k: total[k] for k in ("viewing_seconds", "sessions", "completions", "distinct_titles")},
            }

    def _up_next(self, c, shown: set) -> list[dict]:
        """The next episode of shows finished up to the latest one (one card per show, across sources)."""
        works = self._works(c)
        rows = [r for r in lib.up_next(c, started_s=self.cfg.tracking.resumable_min_seconds) if works.show_key(r) not in shown]
        nexts = {r["id"]: r["next_episode"] for r in rows}
        out = []
        for it in self._grouped(c, rows, self._show_key, 12):
            it["next_episode"], it["next_season"] = nexts.get(it["id"]), it["season"]
            show = it["show"]
            if show.get("anime") is None and it["next_episode"]:      # what is really out, when TMDB / Trakt knows it
                aired = self.catalog.episodes_aired(show.get("title") or "", None)
                at = next_out(aired, it["season"], it["next_episode"])
                if at is None or (at != (it["season"], it["next_episode"]) and lib.episode_seen(c, it["parent_id"], *at)):
                    continue
                it["next_season"], it["next_episode"] = at
            out.append(it)
        return out

    def continue_watching(self, request):
        limit = _q_int(request, "limit", 60, 1, 200)
        with self.ro() as c:
            items = self._grouped(c, self._resumable(c, min(limit * 5, 1000)), self._show_key, limit)
            # Shows waiting on their next episode belong here too (Home shows the same "Up next").
            return {"items": items, "up_next": self._up_next(c, {i["group"] for i in items})}

    def history(self, request):
        type_ = request.query_params.get("type") or None
        if type_ is not None and type_ not in lib.TYPE_FILTERS:
            raise BadRequest(f"type must be one of {', '.join(sorted(lib.TYPE_FILTERS))}")
        incomplete = request.query_params.get("incomplete") == "1"
        completed = request.query_params.get("status") == "completed"
        limit = _q_int(request, "limit", 100, 1, 500)
        with self.ro() as c:
            # One row per film / episode across sources; "stopped part-way" / "completed" judge its newest copy.
            rows = lib.history(c, self.cfg, type_=type_, limit=(limit * 2 + 20) * (3 if incomplete or completed else 1))
            items = self._grouped(c, rows, self._item_key, len(rows), aggregate=True)
            if incomplete:
                items = [i for i in items if i["status"] == "in_progress"]
            if completed:
                items = [i for i in items if i["status"] == "watched"]
            return {"items": items[:limit]}

    def session_list(self, request):
        type_ = request.query_params.get("type") or None
        if type_ is not None and type_ not in lib.TYPE_FILTERS:
            raise BadRequest(f"type must be one of {', '.join(sorted(lib.TYPE_FILTERS))}")
        limit = _q_int(request, "limit", 100, 1, 500)
        with self.ro() as c:
            return {"items": [views.session(s) for s in lib.sessions(c, type_=type_, limit=limit)]}

    def stats(self, request):
        period = request.query_params.get("period", "all")
        if period not in ("day", "week", "month", "year", "all"):
            raise BadRequest("period must be day, week, month, year or all")
        with self.ro() as c:
            st = lib.stats(c, period)
            works = self._works(c)
            top: dict[int, dict] = {}
            for t in st["top_titles"]:       # one work watched from two sources is one top title
                w = top.setdefault(works.root(t["id"]), t)
                if w is not t:
                    w["active_seconds"] = (w["active_seconds"] or 0) + (t["active_seconds"] or 0)
            st["top_titles"] = sorted(top.values(), key=lambda t: -(t["active_seconds"] or 0))
            for t in st["top_titles"]:       # same-named titles of different works stay distinguishable
                row = c.execute("SELECT identity_key FROM media WHERE id=?", (t["id"],)).fetchone()
                key = row[0] if row else None
                t["origin"], t["provider"] = views.origin_of(key), views.provider_of(key)
            return st

    def search(self, request):
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return {"items": []}
        if len(q) > 200:
            raise BadRequest("search text is too long")
        with self.ro() as c:
            works, seen, out = self._works(c), set(), []
            for r in lib.search(c, q, limit=40):           # newest first: one hit per film / episode across sources
                m = c.execute("SELECT id, parent_id, kind, season_number, episode_number FROM media WHERE id=?",
                              (r["id"],)).fetchone()
                k = works.item_key(m)
                if k not in seen:
                    seen.add(k)
                    # where the hit opens: its anime page, its film page, else its media page
                    show_id = m["parent_id"] if m["kind"] == "episode" and m["parent_id"] else m["id"]
                    show_key = r["identity_key"] if show_id == m["id"] else (c.execute(
                        "SELECT identity_key FROM media WHERE id=?", (show_id,)).fetchone() or [None])[0]
                    anime = re.fullmatch(r"anilist:(\d+)", show_key or "")
                    out.append({**r, "show_id": show_id, "show": display_label(c, show_id), "art": f"/api/v1/art/{show_id}?v=thumb",
                                "origin": views.origin_of(r["identity_key"]),
                                "anime": int(anime.group(1)) if anime else None,
                                "work_id": works.work_id(m["id"]) if m["kind"] in ("movie", "video") and not anime else None})
            return {"items": out[:20]}

    def media(self, request):
        with self.ro() as c:
            d = lib.media_detail(c, request.path_params["media_id"])
            out = views.media_detail(c, self.cfg, d, self._works(c))
            out["copies"] = self._copies(c, self._works(c), d["media"])
            out["note"] = d["media"].get("note")
            return out

    def media_note(self, request, body):
        b = _obj(body, {"note"}, {"note"})
        note = _str(b["note"], "note", max_len=4000, required=False) if b["note"] is not None else None
        with self.rw() as c:
            lib.set_note(c, request.path_params["media_id"], note or None)
        return {"ok": True, "note": note or None}

    # ------------------------------------------------------------ films (works: one record per film across sources)
    def _work_row(self, c, work_id: int):
        w = c.execute("SELECT * FROM work WHERE id=?", (work_id,)).fetchone()
        if w is None:
            moved = works_mod.moved_to(c, work_id)
            if moved is not None:
                raise BadRequest("this film was merged into another record of the same film", 409, "moved",
                                 work_id=moved)
            raise BadRequest("no film with that id", 404, "not_found")
        return w

    def work(self, request):
        """A film's own page data, from the database only (fast; metadata comes from /metadata):
        its status across sources, every source's copy with its progress and how to play it,
        sessions, completions and notes."""
        wid = request.path_params["work_id"]
        with self.ro() as c:
            w = dict(self._work_row(c, wid))
            st = lib.work_progress(c, self.cfg, wid)
            if st is None:
                raise BadRequest("no film with that id", 404, "not_found")
            works = self._works(c)
            sources = []
            for mid in st["members"]:
                row = c.execute("SELECT m.*, mp.* FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id"
                                " WHERE m.id=?", (mid,)).fetchone()
                it = views.item(c, self.cfg, {**dict(row), "id": mid}, works)
                files = [s["locator"] for s in c.execute(
                    "SELECT locator FROM media_source WHERE media_id=? AND kind='file' ORDER BY last_seen DESC", (mid,))]
                it["files"] = [{"path": p, "exists": os.path.isfile(p)} for p in files[:5]]
                it["note"] = row["note"]
                it["is_lead"] = mid == st["lead"]
                sources.append(it)
            sources.sort(key=lambda s: (not s["is_lead"], -(s["last_watched_at"] or 0), s["id"]))
            lead = next(s for s in sources if s["is_lead"])
            sessions = []
            for mid in st["members"]:
                sessions += [views.session(s) for s in lib.sessions(c, media_id=mid, limit=100)]
            sessions.sort(key=lambda s: -(s["started_at"] or 0))
            q = ",".join("?" * len(st["members"]))
            completions = [{"at": r["completed_at"], "basis": r["basis"], "source": r["source"], "media_id": r["media_id"]}
                           for r in c.execute(f"SELECT * FROM completion WHERE media_id IN ({q}) ORDER BY completed_at DESC",
                                              st["members"])]
            frame = next((s["frame"] for s in sources if s["frame"] and any(f["exists"] for f in s["files"])), None)
            artwork = next((s["artwork"] for s in sources if s["artwork"]), None)
            backdrop = next((s["backdrop"] for s in sources if s["backdrop"] and s["origin"] != "moviebox"), None)
            ambiguous = c.execute(f"SELECT detail FROM pending_reconciliation WHERE kind='ambiguous-work' AND media_id IN ({q})"
                                  " AND resolved_at IS NULL", st["members"]).fetchall()
        target = lead["resume_target"]
        return {
            "work": {k: w[k] for k in ("id", "kind", "title", "year", "imdb_id", "tmdb_id", "wikidata_id", "basis", "locked",
                                       "identified_at", "identify_note")},
            "state": {**{k: st[k] for k in ("status", "completed", "completed_by", "ever_completed", "completion_count",
                                            "last_completed_at", "last_watched_at", "viewing_seconds", "session_count",
                                            "manual_marks")},
                      "lead": st["lead"], "resume_target": target, "duration": lead["duration"],
                      "progress": lead["progress"], "rule": "The newest thing that happened to any copy decides: a "
                      "completion (tracked or marked) means completed, a resumable position means in progress."},
            "sources": sources, "sessions": sessions[:200], "completions": completions,
            "artwork": artwork, "backdrop": backdrop, "frame": frame,
            "notes": [{"media_id": s["id"], "origin": s["origin"], "provider": s["provider"], "note": s["note"]}
                      for s in sources if s["note"]],
            "note_target": min(st["members"]),
            "ambiguous": [r[0] for r in ambiguous],
        }

    def _identity(self, wid: int) -> dict:
        """The work's external ids, identifying it first when that is due (written through the tracker's
        works module, which merges two works that turn out to be the same film). Network work happens
        outside any database transaction."""
        lock = self._identify_locks.setdefault(wid, threading.Lock())
        with lock:
            with self.ro() as c:
                w = dict(self._work_row(c, wid))
                members = works_mod.members(c, wid)
                q = ",".join("?" * len(members)) or "NULL"
                rows = c.execute(f"SELECT id, title, year, duration, identity_key FROM media WHERE id IN ({q})"
                                 " ORDER BY identity_key LIKE 'local:%', id", members).fetchall()
                aliases = [r[0] for r in c.execute(f"SELECT DISTINCT alias FROM media_alias WHERE media_id IN ({q})", members)]
            out = {"work_id": wid, "imdb_id": w["imdb_id"], "tmdb_id": w["tmdb_id"], "wikidata_id": w["wikidata_id"],
                   "status": "matched" if (w["imdb_id"] or w["wikidata_id"] or w["tmdb_id"]) else (w["identify_note"] or "unidentified"),
                   "note": None, "problems": []}
            if w["kind"] != "movie" or out["status"] == "matched":
                return out
            retry = IDENTIFY_RETRY_S.get(w["identify_note"] or "", 0)
            if w["identified_at"] and time.time() * 1000 - w["identified_at"] < retry * 1000:
                return out
            year = w["year"] or next((r["year"] for r in rows if r["year"]), None)
            duration = next((r["duration"] for r in rows if r["duration"]), None)
            self.catalog.refresh()
            r = self.metadata.identify(w["title"], year, duration, [a for a in aliases if a != w["title"]])
            with self.rw() as c, transaction(c):
                if r["status"] == "matched":
                    wid = works_mod.set_external_ids(c, wid, imdb_id=r.get("imdb_id"), tmdb_id=r.get("tmdb_id"),
                                                     wikidata_id=r.get("wikidata_id"), note="matched")
                else:
                    works_mod.set_external_ids(c, wid, note=r["status"])
            log.info("identified film %s (%s %s): %s %s", out["work_id"], w["title"], year, r["status"], r.get("imdb_id") or "")
            return {**out, "work_id": wid, "status": r["status"], "note": r.get("note"),
                    "imdb_id": r.get("imdb_id"), "tmdb_id": r.get("tmdb_id"), "wikidata_id": r.get("wikidata_id"),
                    "problems": r.get("problems", [])}

    async def _source_meta(self, wid: int) -> dict | None:
        """What a MovieBox / 4KHDHub copy's page says (description, genres, director, IMDb rating as listed):
        the film page's last fallback. Only when the bridge runs; a failure just means no fallback."""
        if not self.video.available:
            return None
        with self.ro() as c:
            keys = [r[0] for r in c.execute("SELECT identity_key FROM media WHERE work_id=? AND identity_key LIKE 'moviebox:%'"
                                            " ORDER BY id", (wid,))]
        for key in keys[:1]:
            parts = key.split(":", 2)
            if len(parts) == 3 and parts[1] in VIDEO_PROVIDERS:
                try:
                    d = await asyncio.wait_for(self.video.title(parts[1], parts[2]), 12)
                except (VideoError, asyncio.TimeoutError) as e:
                    log.info("film page fallback from %s: %s", key, e)
                    return None
                return {"title": d.get("title"), "year": _year(d.get("year")), "description": d.get("description"),
                        "tagline": d.get("tagline"), "genres": d.get("genres"), "director": d.get("director"),
                        "stars": d.get("stars"), "imdb_rating": d.get("imdb_rating"),
                        "source_name": PROVIDER_LABEL.get(parts[1], "MovieBox")}
        return None

    async def work_metadata(self, request):
        """The film page's metadata and ratings (slow providers, cached; see watchweb.metadata). A provider
        failure is reported per provider - it never breaks the page or playback."""
        wid = request.path_params["work_id"]
        ident = await run_in_threadpool(self._identity, wid)
        wid = ident["work_id"]
        with self.ro() as c:
            library = {r[0]: r[1] for r in c.execute("SELECT imdb_id, id FROM work WHERE imdb_id IS NOT NULL")}
            library.update({r[0]: r[1] for r in c.execute("SELECT wikidata_id, id FROM work WHERE wikidata_id IS NOT NULL")})
            library.update({f"tmdb:{r[0]}": r[1] for r in c.execute("SELECT tmdb_id, id FROM work WHERE tmdb_id IS NOT NULL")})
        fallback = await self._source_meta(wid) if ident["status"] != "matched" else None
        if ident["status"] == "matched":
            self.catalog.refresh()
            d = await run_in_threadpool(self.metadata.details, ident, None, library.get)
        else:
            d = await run_in_threadpool(self.metadata.details, {}, fallback, library.get)
        if d["ids"].get("imdb_id") and (d.get("poster_url") or d.get("backdrop_url")):
            self.artwork.remember(f"imdb:{d['ids']['imdb_id']}", d.get("poster_url"), d.get("backdrop_url"))
        d["poster"] = self.images.register(d.pop("poster_url", None), POSTER)
        d["backdrop"] = self.images.register(d.pop("backdrop_url", None), WIDE)
        d["problems"] = ident.get("problems", []) + d.get("problems", [])
        await run_in_threadpool(self.artwork.flush)
        return {"work_id": wid, "moved": wid != request.path_params["work_id"],
                "identity": {k: ident.get(k) for k in ("status", "note", "imdb_id", "tmdb_id", "wikidata_id")}, **d}

    def work_completed(self, request, body):
        b = _obj(body, {"completed"}, {"completed"})
        if not isinstance(b["completed"], bool):
            raise BadRequest("completed must be true or false")
        wid = request.path_params["work_id"]
        with self.rw() as c:
            self._work_row(c, wid)
            try:
                r = lib.mark_work(c, self.cfg, wid, b["completed"])
            except ValueError as e:
                raise BadRequest(str(e), 409, "not_a_film") from None
            st = lib.work_progress(c, self.cfg, wid)
        log.info("film %s marked %s: %s", wid, "completed" if b["completed"] else "not completed", r["message"])
        return {"ok": True, **r, "status": st["status"], "completed": st["completed"]}

    def work_split(self, request, body):
        """Undo a wrong grouping: one source's copy becomes a film of its own (never regrouped automatically)."""
        b = _obj(body, {"media_id"}, {"media_id"})
        mid = _int(b["media_id"], "media_id")
        wid = request.path_params["work_id"]
        with self.rw() as c, transaction(c):
            self._work_row(c, wid)
            if mid not in works_mod.members(c, wid):
                raise BadRequest("that record is not part of this film", 404, "not_found")
            if len(works_mod.members(c, wid)) < 2:
                raise BadRequest("this film has only one source", 409, "alone")
            new = works_mod.split(c, mid)
        return {"ok": True, "work_id": new}

    def _frame_target(self, media_id: int) -> tuple[str, float | None] | None:
        with self.ro() as c:
            m = c.execute("SELECT duration FROM media WHERE id=?", (media_id,)).fetchone()
            if m is None:
                return None
            d = c.execute("SELECT locator FROM media_source WHERE media_id=? AND kind='other' AND locator LIKE 'drive:%'"
                          " ORDER BY last_seen DESC", (media_id,)).fetchone()
            if d is not None:
                return "drive:" + d["locator"].split(":", 1)[1], m["duration"]
            for (p,) in c.execute("SELECT locator FROM media_source WHERE media_id=? AND kind='file'"
                                  " ORDER BY last_seen DESC", (media_id,)).fetchall():
                if os.path.splitext(p)[1].lower() in VIDEO_EXTENSIONS and os.path.isfile(p) and not p.startswith("\\\\"):
                    return p, m["duration"]
        return None

    async def frame(self, request):
        """A frame of a local title's own file (cached); 404 when there is no file or no frame."""
        t = await run_in_threadpool(self._frame_target, request.path_params["media_id"])
        if t and t[0].startswith("drive:"):
            data = await self._drive_frame(t[0][6:], t[1]) if self.features.get("drive") else None
        else:
            data = await self.frames.get(*t) if t else None
        if data is None:
            raise BadRequest("no frame preview", 404, "not_found")
        return Response(data, media_type="image/jpeg", headers=JPEG)

    async def local_thumb(self, request):
        """A frame of a file from a library scan, by its file id (same checks as playing it)."""
        f = self.index.get(request.path_params["file_id"])
        if f is None:
            raise BadRequest("unknown file", 404, "not_found")
        try:
            path = check_play_path(f.path, self.settings.roots())
        except PlayPathError:
            raise BadRequest("unknown file", 404, "not_found") from None
        data = await self.frames.get(path)
        if data is None:
            raise BadRequest("no frame preview", 404, "not_found")
        return Response(data, media_type="image/jpeg", headers=JPEG)

    def local_register(self, request, body):
        """Give a library file that was never played its record and film (the same identity rules as
        playing it): its page then shows metadata, artwork and the other sources of the same film.
        Idempotent - a file already known returns its record."""
        b = _obj(body, {"file_id"}, {"file_id"})
        f = self.index.get(b["file_id"])
        if f is None:
            raise BadRequest("unknown file; open Local Media again to refresh the list", 404, "unknown_file")
        try:
            path = check_play_path(f.path, self.settings.roots())
        except PlayPathError as e:
            raise BadRequest(str(e), 403, "path_refused") from None
        with self.ro() as c:
            known = tracker_state(c, [path]).get(os.path.normcase(os.path.normpath(path)))
        duration = None if known else self.frames.probe_duration(path)
        with self.rw() as c, transaction(c):
            mid = known["id"] if known else ident_mod.resolve_file(c, path, size=f.size, duration=duration)
            works_mod.sync(c, [mid])
            wid = works_mod.work_of(c, mid)
            kind = c.execute("SELECT kind FROM media WHERE id=?", (mid,)).fetchone()[0]
            film = wid is not None and c.execute("SELECT kind FROM work WHERE id=?", (wid,)).fetchone()[0] == "movie"                 and kind != "episode"
        return {"media_id": mid, "work_id": wid if film else None, "kind": kind, "created": not known}

    def mark_watched(self, request, body):
        b = _obj(body, {"watched"}, {"watched"})
        if not isinstance(b["watched"], bool):
            raise BadRequest("watched must be true or false")
        with self.rw() as c:
            msg = lib.mark_watched(c, self.cfg, request.path_params["media_id"], b["watched"])
        return {"ok": True, "message": msg}

    def _removal_set(self, c, row: dict, show: bool) -> tuple[list[int], bool]:
        """The records whose viewing goes when a title is removed: the film, the episode or (show=True,
        or a series row) the whole show - from every source of its work. -> (media ids, whole show)."""
        works = self._works(c)
        whole = show or row["kind"] == "series"
        if whole:
            sid = row["parent_id"] or row["id"]
            return list(works.members(sid)), True
        if row["kind"] == "episode":
            return [row["id"]] + [x["media_id"] for x in self._copies(c, works, row, watched_only=False)], False
        return list(works.members(row["id"])), False

    def remove_from_history(self, request, body):
        """Delete a title's viewing records everywhere (watchtracker.forget): sessions, progress,
        completions, imported app progress - of every source's copy - after a verified backup, in
        one transaction; then the owning apps' own histories. Media and identity records, the
        watchlist and artwork stay, so the title is still found, played and tracked afresh."""
        from watchtracker import forget as forget_mod
        b = _obj(body or {}, {"show"})
        show = b.get("show", False)
        if not isinstance(show, bool):
            raise BadRequest("show must be true or false")
        with self.rw() as c:
            row = dict(lib._media(c, request.path_params["media_id"]))
            if row["merged_into"]:
                row = dict(lib._media(c, lib.ident_mod.follow_merges(c, row["id"])))
            ids, whole = self._removal_set(c, row, show)
            family = sorted({i for m in ids for i in lib._family(c, m, whole_show=whole)[1]})
            q = ",".join("?" * len(family))
            if c.execute(f"SELECT 1 FROM playback_session WHERE state = 'active' AND media_id IN ({q}) LIMIT 1",
                         family).fetchone():
                raise BadRequest("this title is playing right now; close the mpv window first", 409, "playing")
            r = forget_mod.forget_many(self.paths, c, self.cfg, ids, whole_show=whole)
            label = display_label(c, row["parent_id"] if whole and row["parent_id"] else row["id"])
        log.info("removed from history: %s (media %s; %s sessions)", label, r["media_ids"], r["sessions"])
        return {"ok": True, "label": label, "whole_show": whole, "media_ids": r["media_ids"],
                "sources": len(ids), "sessions": r["sessions"], "completions": r["completions"],
                "imported": r["imported"], "backup": str(r["backup"]),
                "apps": [{k: v for k, v in a.items()} for a in r.get("apps", [])]}

    # ------------------------------------------------------------ watchlist
    def _wl(self, c, r) -> dict:
        d = {"id": r["id"], "title": r["title"], "label": r["label"], "note": r["note"], "media_id": r["media_id"],
             "added_at": r["added_at"], "removed_at": r["removed_at"], "watched": bool(r["watched"]),
             "resume_position": r["resume_position"], "identity_key": r.get("identity_key"), "kind": r.get("kind"),
             "year": r.get("year"), "found_in": r.get("found_in"),
             "artwork": self.images.register(r.get("artwork_url")), "open": self._wl_open(r.get("identity_key"))}
        if re.fullmatch(CATALOG_KEY, r.get("identity_key") or ""):
            d["open"] = {"find": {"title": r["title"], "year": r.get("year"), "kind": r.get("kind")}}
            # Since then it may have been played from one of the sources: that record's progress is this title's.
            found = self._works(c).find(Title(r["kind"], r["title"], r.get("year"), "catalog"))
            if found:
                r = {**r, "media_id": found[0]}
        if r["media_id"]:
            m = c.execute("SELECT m.*, mp.* FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id"
                          " WHERE m.id=?", (r["media_id"],)).fetchone()
            if m is not None:
                d["item"] = views.item(c, self.cfg, {**dict(m), "id": r["media_id"]}, self._works(c))
                d["artwork"] = d["artwork"] or d["item"]["artwork"]
        return d

    def watchlist(self, request):
        with self.ro() as c:
            return {"items": [self._wl(c, r) for r in lib.watchlist_list(c)]}

    @staticmethod
    def _wl_open(key):
        """Where the page opens a watchlist entry that has no media row yet."""
        if not key:
            return None
        if key.startswith("anilist:") and key.count(":") == 1:
            return {"anime": int(key.split(":")[1])}
        parts = key.split(":", 2)
        if parts[0] == "moviebox" and len(parts) == 3 and parts[1] in VIDEO_PROVIDERS:
            return {"video": {"provider": parts[1], "subject": parts[2]}}
        return None

    async def watchlist_add(self, request, body):
        """By media id, by free text (as before), or by a title found in MovieBox /
        4KHDHub / AniList - possibly never played. For the last, the page names only
        the provider id; title, year, kind and artwork come from the provider."""
        b = _obj(body, {"title", "media_id", "note", "video", "anime", "catalog"}, set())
        if sum(k in b for k in ("media_id", "video", "anime", "catalog")) > 1:
            raise BadRequest("name at most one of media_id, video, anime or catalog")
        note = _str(b.get("note"), "note", max_len=500, required=False)
        meta = {}
        if "video" in b:
            t = _obj(b["video"], {"provider", "subject"}, {"provider", "subject"})
            provider = t["provider"]
            if provider not in VIDEO_PROVIDERS:
                raise BadRequest(PROVIDER_ERROR)
            try:
                subject = valid_subject(provider, t["subject"])
            except VideoError as e:
                raise BadRequest(str(e)) from None
            d = await self.video.title(provider, subject)
            meta = {"identity_key": identity_key(provider, subject, 0, 0), "title": d["title"] or subject,
                    "kind": "series" if d["series"] else "movie", "year": _year(d.get("year")), "found_in": provider,
                    "artwork_url": self.images.url_of(d.get("poster"))}
        elif "anime" in b:
            t = _obj(b["anime"], {"anilist"}, {"anilist"})
            aid = _int(t["anilist"], "anilist", 1, 10**9)
            d = await self.anime.detail(aid)
            meta = {"identity_key": f"anilist:{aid}", "title": d["title"] or f"AniList {aid}", "kind": "anime",
                    "year": d.get("year"), "found_in": "anilist", "artwork_url": self.images.url_of(d.get("cover"))}
        elif "catalog" in b:
            # A film or show from Movies / Series: no source is known yet, it is looked for when it is opened.
            t = _obj(b["catalog"], {"id", "title", "kind", "year", "poster"}, {"id", "title", "kind"})
            if t["kind"] not in ("movie", "series") or not re.fullmatch(CATALOG_KEY, str(t["id"])):
                raise BadRequest("not a catalog title")
            meta = {"identity_key": t["id"], "title": _str(t["title"], "title", max_len=300), "kind": t["kind"],
                    "year": _year(t.get("year")), "found_in": "catalog", "artwork_url": self.images.url_of(t.get("poster"))}
        return await run_in_threadpool(self._watchlist_write, b, note, meta)

    def _same_work_entry(self, c, meta) -> dict | None:
        """An active watchlist entry for another source's copy of this MovieBox / 4KHDHub title."""
        works = self._works(c)
        cand = Title(meta["kind"], meta["title"], meta.get("year"), meta.get("found_in"))
        roots = {works.root(m) for m in works.find(cand)}
        row = c.execute("SELECT id FROM media WHERE identity_key=?", (meta["identity_key"],)).fetchone()
        if row is not None:
            roots.add(works.root(row["id"]))
        for w in c.execute("SELECT id, media_id, identity_key, title, kind, year FROM watchlist"
                           " WHERE removed_at IS NULL AND kind IN ('movie', 'series')").fetchall():
            m = c.execute("SELECT id, parent_id FROM media WHERE identity_key=?", (w["identity_key"],)).fetchone()
            if m is not None and works.root(m["parent_id"] or m["id"]) in roots:
                return dict(w)
            if m is None and same_work(cand, Title(w["kind"], w["title"], w["year"], key_provider(w["identity_key"]))):
                return dict(w)
        return None

    def _watchlist_write(self, b, note, meta):
        with self.rw() as c:
            if meta and meta["kind"] in ("movie", "series"):
                dup = self._same_work_entry(c, meta)
                if dup is not None and dup["identity_key"] != meta["identity_key"]:
                    return 200, {"id": dup["id"], "media_id": dup["media_id"], "existing": True}
            if meta:
                title = meta.pop("title")
                r = lib.watchlist_add(c, title, note=note or None, **meta)
                return (200 if r.get("existing") else 201), {"id": r["id"], "media_id": r["media_id"],
                                                             "existing": bool(r.get("existing"))}
            media_id = _int(b["media_id"], "media_id") if b.get("media_id") is not None else None
            title = _str(b.get("title"), "title", max_len=300, required=media_id is None)
            if media_id is not None:
                lib._media(c, media_id)
                title = title or display_label(c, media_id)
            r = lib.watchlist_add(c, title, media_id=media_id, note=note or None)
        return 201, {"id": r["id"], "media_id": r["media_id"]}

    def watchlist_remove(self, request, body):
        _obj(body or {}, set())
        with self.rw() as c:
            ok = lib.watchlist_remove(c, request.path_params["entry_id"])
        if not ok:
            raise BadRequest("no active watchlist entry with that id", 404, "not_found")
        return {"ok": True}

    # ------------------------------------------------------------ local media
    def local_overview(self, request):
        roots = self.settings.roots()
        return {"roots": [{"index": i, "path": r, "exists": os.path.isdir(r)} for i, r in enumerate(roots)],
                "extensions": sorted(VIDEO_EXTENSIONS)}

    def local_add_root(self, request, body):
        b = _obj(body, {"path"}, {"path"})
        try:
            roots = self.settings.add_root(b["path"])
        except SettingsError as e:
            raise BadRequest(str(e), 422, "invalid_folder") from None
        return {"roots": [{"index": i, "path": r, "exists": True} for i, r in enumerate(roots)]}

    def local_remove_root(self, request, body):
        b = _obj(body, {"path"}, {"path"})
        try:
            roots = self.settings.remove_root(b["path"])
        except SettingsError as e:
            raise BadRequest(str(e), 404, "not_found") from None
        return {"roots": [{"index": i, "path": r, "exists": os.path.isdir(r)} for i, r in enumerate(roots)]}

    def local_files(self, request):
        roots = self.settings.roots()
        i = _q_int(request, "root", 0, 0, 10**6)
        if i >= len(roots):
            raise BadRequest("no library folder with that index", 404, "not_found")
        root = roots[i]
        if not os.path.isdir(root):
            raise BadRequest(f"the folder is not available: {root}", 409, "folder_missing")
        files, stats = self.index.scan(root)
        with self.ro() as c:
            state = tracker_state(c, [f.path for f in files])
            works = self._works(c)
            out = []
            for f in files:
                t = state.get(os.path.normcase(os.path.normpath(f.path)))
                # thumb: a frame of the file (cached after the first look); a known film's poster comes with "media"
                entry = {"id": f.id, "name": os.path.basename(f.path), "rel": f.rel,
                         "folder": os.path.dirname(f.rel), "size": f.size, "mtime": int(f.mtime * 1000),
                         "thumb": f"/api/v1/local/thumb/{f.id}"}
                if t:
                    entry["media"] = views.item(c, self.cfg, {**t, "id": t["id"]}, works)
                out.append(entry)
        return {"root": root, "files": out, "scan": stats}

    # ------------------------------------------------------------ playback
    async def play(self, request, body):
        """One validated target: local (a file id from a scan), media (a title the
        tracker knows; anime titles go to anime-sh, MovieBox titles to the bridge),
        anime (AniList id + episode) or video (a release id from a release list)."""
        b = _obj(body, {"local", "media", "anime", "video", "download", "drive", "youtube", "from_start"})
        from_start = b.get("from_start", False)
        if not isinstance(from_start, bool):
            raise BadRequest("from_start must be true or false")
        if sum(k in b for k in ("local", "media", "anime", "video", "download", "drive", "youtube")) != 1:
            raise BadRequest("name exactly one target: local, media, anime, video, download, drive or youtube")
        if "youtube" in b:
            self._need("youtube", "YouTube")
            t = _obj(b["youtube"], {"video", "list", "embed"}, {"video"})
            if not isinstance(t.get("embed", False), bool):
                raise BadRequest("embed must be true or false")
            try:
                video, lst = valid_video(t["video"]), valid_list(t["list"]) if t.get("list") is not None else None
            except ValueError as e:
                raise BadRequest(str(e)) from None
            job = await self.youtube.play(video, lst, from_start=from_start, embed=t.get("embed", False))
            return 202, job.dto()          # a failed one too: its message is what the viewer is told
        if "drive" in b:
            self._need("drive", "My Drive")
            t = _obj(b["drive"], {"file_id"}, {"file_id"})
            return await run_in_threadpool(self._play_drive, _str(t["file_id"], "file_id", max_len=64), from_start)
        if "download" in b:
            self._need("downloads", "Downloads")
            t = _obj(b["download"], {"download_id"}, {"download_id"})
            job = await self.video.play_download(_str(t["download_id"], "download_id", max_len=32),
                                                 from_start=from_start)
            return 202, job.dto()
        if "video" in b:
            t = _obj(b["video"], {"release_id", "caption_id"}, {"release_id"})
            rid = _str(t["release_id"], "release_id", max_len=32)
            cid = _str(t.get("caption_id"), "caption_id", max_len=32, required=False)
            job = await self.video.play(rid, cid, from_start=from_start)
            return 202, job.dto()
        if "anime" in b:
            t = _obj(b["anime"], {"anilist", "episode", "audio", "source"}, {"anilist", "episode"})
            aid = _int(t["anilist"], "anilist", 1, 10**9)
            audio = t.get("audio")
            if audio is None:       # Up next: the language this show was last watched in
                audio, _why = await self.anime.preferred_audio(aid)
            return await self._play_anime(aid, t["episode"], audio, t.get("source"), from_start)
        if "media" in b:
            t = _obj(b["media"], {"media_id"}, {"media_id"})
            media_id = _int(t["media_id"], "media_id")
            plan = await run_in_threadpool(self._plan, media_id, from_start)
            if plan is None:
                raise BadRequest("no media with that id", 404, "not_found")
            if plan.route == "anime-sh":
                aid, ep = int(plan.app_args[1].split(":")[1]), float(plan.app_args[3])
                # Resume in the language it was last watched in (else anime-sh's default),
                # never a hard-coded sub: the tracker's row knows the episode, not the audio.
                audio, _why = await self.anime.preferred_audio(aid)
                return await self._play_anime(aid, ep, audio, None, from_start, label=plan.label)
            if plan.route == "youtube":
                self._need("youtube", "YouTube")
                lst = await run_in_threadpool(self._youtube_list_of, media_id)
                job = await self.youtube.play(plan.target, lst, from_start=from_start, media_id=media_id)
                return 202, job.dto()
            if plan.route == "drive":
                self._need("drive", "My Drive")
                try:
                    return await run_in_threadpool(self._play_drive, plan.target, from_start, media_id)
                except BadRequest as e:
                    if e.code != "unknown_file":
                        raise
                    # The Drive file was deleted (to free storage) or moved: play another source's copy of the
                    # same film / episode, which resumes from the shared point.
                    other = await run_in_threadpool(self._stream_copy, media_id)
                    if other is None:
                        raise
                    key, label = other
                    job = await self.video.play_identity(key, from_start=from_start, label=label)
                    return 202, job.dto()
            if plan.route == "moviebox":
                key = await run_in_threadpool(self._identity_of, media_id)
                job = await self.video.play_identity(key, from_start=from_start, label=plan.label)
                return 202, job.dto()
        return await run_in_threadpool(self._play_file, b, from_start)

    # ------------------------------------------------------------ ready before it is asked for
    async def warm(self, request, body):
        """The app is open: what would be resumed next is made ready now, so that resuming it does not wait."""
        _obj(body, set())
        # Asked often, done when it is worth it: nothing playing, and either something was played since the last time
        # (its prepared answer is used up, and Continue Watching has moved) or a few minutes have passed.
        fresh = self._warmed_at > self.jobs.newest() and time.time() - self._warmed_at < WARM_AGAIN_S
        if fresh or (self._warming is not None and not self._warming.done()) or self.jobs.active():
            return {"started": False}
        self._warmed_at = time.time()
        self._warming = asyncio.create_task(self._warm())
        return {"started": True}

    def _warm_plans(self) -> list:
        with self.ro() as c:
            items = self._grouped(c, self._resumable(c, 60), self._show_key, WARM_TITLES)
            return [(it["id"], plan) for it in items
                    if (plan := actions.resume_plan(c, self.cfg, it["id"])) is not None]

    async def _warm(self) -> None:
        """One after another, and only a head start: whatever fails here is asked again, and reported, by Play."""
        try:
            plans = await run_in_threadpool(self._warm_plans)
        except Exception as e:  # noqa: BLE001
            log.info("warm: %s", e)
            return
        for media_id, plan in plans:
            try:
                if plan.route == "youtube" and self.features.get("youtube"):
                    await run_in_threadpool(self.youtube.make_ready, plan.target)
                elif plan.route == "moviebox":
                    await self.video.warm_identity(await run_in_threadpool(self._identity_of, media_id))
                elif plan.route == "anime-sh":
                    aid, ep = int(plan.app_args[1].split(":")[1]), float(plan.app_args[3])
                    audio, _why = await self.anime.preferred_audio(aid)
                    await self.anime.prepare(aid, ep, audio=audio)
            except Exception as e:  # noqa: BLE001
                log.info("warm %s %s: %s", plan.route, media_id, e)

    def _youtube_list_of(self, media_id: int) -> str | None:
        """The playlist (show) a YouTube episode belongs to, so Next / Previous work when it is resumed."""
        with self.ro() as c:
            r = c.execute("SELECT p.identity_key FROM media m JOIN media p ON p.id = m.parent_id WHERE m.id = ?",
                          (media_id,)).fetchone()
        key = r[0] if r is not None else ""
        return key.split(":", 2)[2] if key.startswith("youtube:list:") else None

    # ------------------------------------------------------------ YouTube
    async def _yt(self, coro):
        try:
            return await coro
        except YouTubeUnavailable as e:
            log.info("youtube: %s", e)
            raise BadRequest("YouTube is not answering right now; please try again in a moment", 502, "youtube_unavailable") from None

    async def youtube_search(self, request):
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return {"shows": [], "videos": []}
        if len(q) > 200:
            raise BadRequest("search text is too long")
        return await self._yt(self.youtube.search(q))

    async def youtube_show(self, request):
        try:
            lst = valid_list(request.query_params.get("list"))
        except ValueError as e:
            raise BadRequest(str(e)) from None
        return await self._yt(self.youtube.show(lst))

    async def youtube_following(self, request):
        return await self.youtube.following()

    async def youtube_follow(self, request, body):
        b = _obj(body, {"list", "on"}, {"list", "on"})
        try:
            lst = valid_list(b["list"])
        except ValueError as e:
            raise BadRequest(str(e)) from None
        if not isinstance(b["on"], bool):
            raise BadRequest("on must be true or false")
        return await self._yt(self.youtube.follow(lst, b["on"]))

    def youtube_embed_event(self, request, body):
        """What YouTube's frame in the page did (a C1 event); the answer says what the page should do now."""
        b = _obj(body, {"ev", "item_id", "position_s", "duration_s", "from_s", "to_s", "paused", "buffering", "speed", "reason",
                        "code", "message"},
                 {"ev", "item_id"})
        if b["ev"] not in ("opened", "tick", "pause", "resume", "seek", "speed", "ended", "error", "closed"):
            raise BadRequest("unknown event")
        ev = {"ev": b["ev"], "item_id": _str(b["item_id"], "item_id", max_len=64)}
        for k in ("position_s", "duration_s", "from_s", "to_s", "speed"):
            v = b.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e7:
                ev[k] = float(v)
        for k in ("paused", "buffering"):
            if isinstance(b.get(k), bool):
                ev[k] = b[k]
        for k in ("reason", "code", "message"):
            if isinstance(b.get(k), str):
                ev[k] = b[k][:200]
        return self.web_host.event(ev)

    async def youtube_subscriptions(self, request):
        return await self.youtube.subscriptions()

    def youtube_subs_import(self, request, body):
        b = _obj(body, {"text"}, {"text"})
        r = self.youtube.import_subscriptions(_str(b["text"], "text", max_len=60_000))
        if not r["added"] and not r["channels"]:
            raise BadRequest("no YouTube channels in that file", 400, "no_channels")
        return r

    async def youtube_channel(self, request):
        cid = request.query_params.get("id") or ""
        if not re.match(r"^UC[\w-]{22}$", cid):
            raise BadRequest("id must be a YouTube channel id")
        page = _q_int(request, "page", 0, 0, 400)
        return await self._yt(self.youtube.channel(cid, page))

    async def youtube_subs_add(self, request, body):
        b = _obj(body, {"channel"}, {"channel"})
        try:
            return await self._yt(self.youtube.subscribe(_str(b["channel"], "channel", max_len=300)))
        except ValueError as e:
            raise BadRequest(str(e), 400, "not_a_channel") from None

    def youtube_subs_remove(self, request, body):
        b = _obj(body, {"channel"}, {"channel"})
        return self.youtube.unsubscribe(_str(b["channel"], "channel", max_len=40))

    def youtube_settings(self, request):
        return self.youtube.settings()

    def youtube_set_settings(self, request, body):
        b = _obj(body, {"skip_sponsors"}, {"skip_sponsors"})
        if not isinstance(b["skip_sponsors"], bool):
            raise BadRequest("skip_sponsors must be true or false")
        return self.youtube.set_settings(b["skip_sponsors"])

    def youtube_cookies(self, request, body):
        b = _obj(body, {"text"}, {"text"})
        text = b["text"]
        if not isinstance(text, str) or len(text) > 60_000:
            raise BadRequest("that is not a cookies file")
        try:
            return self.youtube.set_cookies(text)
        except ValueError as e:
            raise BadRequest(str(e)) from None

    async def video_prepare(self, request, body):
        b = _obj(body, {"release_id"}, {"release_id"})
        return await self.video.prepare(_str(b["release_id"], "release_id", max_len=32))

    async def anime_prepare(self, request, body):
        b = _obj(body, {"anilist", "episode", "audio", "source"}, {"anilist", "episode"})
        aid = _int(b["anilist"], "anilist", 1, 10**9)
        audio = b.get("audio")
        if audio is None:
            audio, _why = await self.anime.preferred_audio(aid)
        try:
            episode = valid_episode(b["episode"])
        except ValueError as e:
            raise BadRequest(str(e)) from None
        return await self.anime.prepare(aid, episode, audio=audio, sid=b.get("source"))

    def youtube_prefetch(self, request, body):
        b = _obj(body, {"video"}, {"video"})
        try:
            video = valid_video(b["video"])
        except ValueError as e:
            raise BadRequest(str(e)) from None
        return self.youtube.prefetch(video)

    def youtube_signin(self, request, body):
        _obj(body, set())
        if self.platform == "android-tv":           # the family's TV holds nobody's account
            raise BadRequest("Signing in is not available on this TV.")
        try:
            return self.youtube.start_sign_in()
        except ValueError as e:
            raise BadRequest(str(e)) from None

    def _stream_copy(self, media_id: int) -> tuple[str, str] | None:
        """(identity key, label) of another source's copy of this film / episode that the website can stream."""
        with self.ro() as c:
            ids = self._same_item(c, media_id)[1:]
            for mid in sorted(ids, key=lambda m: -(c.execute("SELECT COALESCE(MAX(last_watched_at), 0) FROM media_progress"
                                                             " WHERE media_id=?", (m,)).fetchone()[0])):
                plan = actions.resume_plan(c, self.cfg, mid)
                if plan is not None and plan.route == "moviebox":
                    key = c.execute("SELECT identity_key FROM media WHERE id=?", (mid,)).fetchone()[0]
                    return key, plan.label
        return None

    def _same_item(self, c, media_id: int) -> list[int]:
        """Every record of the same film or episode across the work's sources (Drive, local file, the hub sites),
        lengths permitting; `media_id` first."""
        row = c.execute("SELECT id, kind, parent_id, season_number, episode_number, duration, work_id FROM media WHERE id=?",
                        (media_id,)).fetchone()
        if row is None:
            return [media_id]
        out = [media_id]
        if row["kind"] in ("movie", "video") and row["work_id"] is not None:
            cands = [(m,) for m in works_mod.members(c, row["work_id"]) if m != media_id]
            rows = [c.execute("SELECT id, duration FROM media WHERE id=?", m).fetchone() for m in cands]
        elif row["kind"] == "episode" and row["parent_id"] is not None:
            series = c.execute("SELECT work_id FROM media WHERE id=?", (row["parent_id"],)).fetchone()
            shows = [m for m in works_mod.members(c, series["work_id"])] if series and series["work_id"] is not None else []
            rows = [c.execute("SELECT id, duration FROM media WHERE parent_id=? AND season_number IS ? AND episode_number=?"
                              " AND merged_into IS NULL AND id != ?",
                              (s, row["season_number"], row["episode_number"], media_id)).fetchone() for s in shows]
        else:
            rows = []
        out += [r["id"] for r in rows if r is not None and durations_compatible(row["duration"], r["duration"])]
        return out

    def _newest_copy(self, c, ids: list[int]) -> int | None:
        """Of several records of one film / episode, the one to resume from (the newest; a short peek aside)."""
        return lib.resume_copy(c, self.cfg, ids)

    def _film_resume(self, c, media_id: int, own: float) -> float:
        """Where to start a Drive / local copy of a film or episode: the resume point of whichever copy of it was
        watched most recently (watched half on MovieBox -> the file continues there); else its own."""
        best = self._newest_copy(c, self._same_item(c, media_id))
        if best is None or best == media_id:
            return own
        plan = actions.resume_plan(c, self.cfg, best)
        return plan.position if plan else own

    def _identity_of(self, media_id):
        with self.ro() as c:
            return c.execute("SELECT identity_key FROM media WHERE id=?", (media_id,)).fetchone()[0]

    def _plan(self, media_id, from_start):
        with self.ro() as c:
            return actions.resume_plan(c, self.cfg, media_id, from_start=from_start)

    async def _play_anime(self, aid, episode, audio, source, from_start, label=None):
        try:
            episode = valid_episode(episode)
        except ValueError as e:
            raise BadRequest(str(e)) from None
        if audio not in ("sub", "dub"):
            raise BadRequest("audio must be sub or dub")
        if source is not None and (not isinstance(source, str) or len(source) > 64):
            raise BadRequest("source must be an id from the source list")
        job = await self.anime.play(aid, episode, audio=audio, sid=source, from_start=from_start, label=label)
        return 202, job.dto()

    def _play_file(self, b, from_start):
        self._need("local", "Playing files from this device's library")
        if "local" in b:
            t = _obj(b["local"], {"file_id"}, {"file_id"})
            f = self.index.get(t["file_id"])
            if f is None:
                raise BadRequest("unknown file; open Local Media again to refresh the list", 404, "unknown_file")
            try:
                path = check_play_path(f.path, self.settings.roots())
            except PlayPathError as e:
                raise BadRequest(str(e), 403, "path_refused") from None
            with self.ro() as c:
                known = tracker_state(c, [path]).get(os.path.normcase(os.path.normpath(path)))
                start = 0.0
                if known and not from_start:
                    plan = actions.resume_plan(c, self.cfg, known["id"])
                    start = self._film_resume(c, known["id"], plan.position if plan else 0.0)
                label = display_label(c, known["id"]) if known else os.path.basename(path)
            target = {"local": {"file_id": f.id}}
        else:
            media_id = b["media"]["media_id"]
            plan = self._plan(media_id, from_start)
            if plan.route == "moviebox":
                raise BadRequest(views.PLAY_ELSEWHERE["moviebox"], 409, "play_in_app")
            if plan.route != "mpv" or plan.target_kind != "file":
                raise BadRequest("no playable file is known for this title (moved or deleted?)", 409, "unavailable")
            # A file the tracker recorded for this title: same checks as a library file, minus the folder.
            if os.path.splitext(plan.target)[1].lower() not in VIDEO_EXTENSIONS or not os.path.isfile(plan.target):
                raise BadRequest("the recorded file is not a playable video file", 403, "path_refused")
            path, label = os.path.realpath(plan.target), plan.label
            start = plan.position
            if not from_start:
                with self.ro() as c:
                    start = self._film_resume(c, media_id, plan.position)
            target = {"media": {"media_id": media_id}}
        job = self.jobs.start_local(path, start=start, label=label, target=target)
        status = 500 if job.state == "failed" else 202
        return status, job.dto()

    def job_stop(self, request, body):
        _obj(body or {}, set())
        j = self.jobs.get(request.path_params["job_id"])
        if j is None:
            raise BadRequest("no such job", 404, "not_found")
        if j.kind != "anime":
            if self.features["stop_any"]:               # the TV: any job's player screen can be closed from here
                j._stopping = True
                if getattr(j._proc, "is_player", False):
                    j._proc.stop()
                    return {"ok": True, "result": "stop sent to the player"}
                if j._task is not None and not j._task.done():
                    j._task.cancel()
                    return {"ok": True, "result": "cancelled before the player started"}
                return {"ok": True, "result": "not running"}
            return {"ok": True, "result": self._stop_job(j)}
        if self.player_host is None and j.pid is not None and j.state in ("launching", "playing"):
            j._stopping = True
            self._end_player(j)                         # quit; and if it does not respond, the rest of the ladder
            return {"ok": True, "result": "quit sent to mpv"}
        return {"ok": True, "result": self.anime.stop(j)}

    def _stop_job(self, j) -> str:
        """Stop a local / video job (runs off the event loop). Never leaves a player behind: one still being
        started is ended as soon as its pid is known (VideoService._launch)."""
        if j.state not in ("resolving", "launching", "playing"):
            return "not running"
        j._stopping = True
        if j.pid is None:
            if j._task is not None and not j._task.done():
                if j._loop is not None:
                    j._loop.call_soon_threadsafe(j._task.cancel)
                else:
                    j._task.cancel()
            return "cancelled before the player started"
        r = self._end_player(j)
        log.info("job %s stopped: player %s %s in %d ms", j.id, r.pid, r.how, r.ms)
        return f"player {r.how}"

    def player_stop(self, request, body):
        """Stop the player of an active session (Now playing), whoever started it - also one that hangs."""
        _obj(body or {}, set())
        cur = self.web_host.current
        if cur is not None and cur.alive and cur._session is not None and cur._session.sid == request.path_params["session_id"]:
            for j in self.jobs.active():                  # the page's YouTube frame (never this server's own pid)
                if getattr(j._proc, "handle", None) is cur:
                    j._stopping = True
            cur.stop()
            return {"ok": True, "pid": None, "how": "closed", "ms": 0}
        if self.player_host is not None:
            raise BadRequest("stop it from the player screen", 409, "not_on_desktop")
        with self.ro() as c:
            row = c.execute("SELECT i.pid, i.started_at, i.ipc_path FROM playback_session s JOIN player_instance i"
                            " ON i.id = s.instance_id WHERE s.id = ? AND s.state = 'active'",
                            (request.path_params["session_id"],)).fetchone()
        if row is None:
            raise BadRequest("that player is not running any more", 404, "not_found")
        for j in self.jobs.active():
            if j.pid == row["pid"]:
                j._stopping = True
                if j.kind == "anime" and j._handle is not None:
                    j._handle.quit()
        r = player_ctl.stop_instance(row)
        log.info("player %s stopped from the page: %s in %d ms", r.pid, r.how, r.ms)
        if not r.stopped:
            raise BadRequest(f"the player could not be stopped ({r.detail})", 409, "not_stoppable")
        return {"ok": True, **r.dto()}

    def job(self, request):
        j = self.jobs.get(request.path_params["job_id"])
        if j is None:
            raise BadRequest("no such job", 404, "not_found")
        return j.dto()

    # ------------------------------------------------------------ anime (anime-sh)
    def _ep_key(self, aid, episode):
        from watchtracker.identity import _fmt_ep
        return f"anilist:{aid}:e{_fmt_ep(float(episode))}"

    def _anime_states(self, aid) -> dict:
        """Tracker state per episode of a show (for the episode grid)."""
        with self.ro() as c:
            rows = c.execute(
                "SELECT m.id, m.kind, m.episode_number, m.identity_key, mp.resume_position, mp.duration,"
                " mp.latest_completed, mp.watched, mp.completion_count, mp.coverage_seconds,"
                " mp.last_watched_at, mp.total_active_seconds FROM media m"
                " LEFT JOIN media_progress mp ON mp.media_id = m.id"
                " WHERE (m.identity_key = ? OR m.identity_key LIKE ?) AND m.merged_into IS NULL",
                (f"anilist:{aid}", f"anilist:{aid}:e%")).fetchall()
        out = {}
        for r in rows:
            if r["kind"] == "series" or (r["last_watched_at"] is None and r["resume_position"] is None
                                         and not r["watched"]):
                continue                  # no viewing recorded (e.g. removed from the history): no state
            ep = r["episode_number"] if r["kind"] == "episode" else 1.0
            target = resume_target(r["resume_position"], bool(r["latest_completed"]), self.cfg.tracking.resume_completed)
            out[f"{float(ep):g}"] = {
                "media_id": r["id"], "resume_target": target, "duration": r["duration"],
                "watched": bool(r["watched"]), "completion_count": r["completion_count"] or 0,
                "coverage": (r["coverage_seconds"] or 0) / r["duration"] if r["duration"] else 0,
                "last_watched_at": r["last_watched_at"], "viewing_seconds": r["total_active_seconds"] or 0}
        return out

    def _anime_resume(self, aid, episode):
        """The tracker's resume point for one episode, or None when it never saw it."""
        with self.ro() as c:
            r = c.execute("SELECT mp.resume_position, mp.latest_completed FROM media m"
                          " JOIN media_progress mp ON mp.media_id = m.id"
                          " WHERE m.identity_key IN (?, ?) AND m.kind != 'series' AND m.merged_into IS NULL"
                          " ORDER BY m.kind = 'episode' DESC LIMIT 1",
                          (self._ep_key(aid, episode), f"anilist:{aid}" if float(episode) == 1.0 else "-")).fetchone()
        if r is None or r["resume_position"] is None:
            return None
        return resume_target(r["resume_position"], bool(r["latest_completed"]), self.cfg.tracking.resume_completed)

    def _anime_write_back(self, aid, episode) -> dict:
        from watchtracker.adapters import anime_sh as anime_adapter
        with self.rw() as c:
            return anime_adapter.sync_back(c, self.paths, self.cfg, only=(aid, float(episode)))

    def anime_status(self, request):
        # available = playback (anime-sh installed); the catalog comes from AniList directly.
        return {"available": self.anime.available, "catalog": True, "reason": self.anime.reason}

    async def anime_search(self, request):
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return {"items": []}
        if len(q) > 200:
            raise BadRequest("search text is too long")
        return await self._flushed({"items": await self.anime.search(q)})

    async def anime_discover(self, request):
        return await self._flushed(await self.anime.discover())

    async def anime_detail(self, request):
        return await self._flushed(await self.anime.detail(request.path_params["anilist"]))

    async def _flushed(self, result):
        """Persist artwork learned while building a response (a small atomic write, off the loop)."""
        await run_in_threadpool(self.artwork.flush)
        return result

    def _audio_q(self, request):
        audio = request.query_params.get("audio", "sub")
        if audio not in ("sub", "dub"):
            raise BadRequest("audio must be sub or dub")
        return audio

    async def anime_info_page(self, request):
        """The anime page's catalogue half (watchweb.animeinfo): AniList, Kitsu and - with a Client ID -
        MyAnimeList. Separate from /anime/<id> so a slow or failing provider never holds up playback."""
        aid = request.path_params["anilist"]
        if not 0 < aid < 10**9:
            raise BadRequest("not an AniList id", 404, "not_found")
        library = await run_in_threadpool(self._anime_library)
        try:
            out = await self.anime_info.info(aid, library)
        except LookupError:
            raise AnimeError(f"AniList has no anime with id {aid}", 404, "not_found") from None
        except AniListError as e:
            raise AnimeError(str(e), 502, "anilist_unavailable") from None
        return await self._flushed(out)

    def _anime_library(self) -> set[int]:
        """AniList ids of the anime the tracker has a record of (related cards say "In your library")."""
        with self.ro() as c:
            keys = [r[0] for r in c.execute("SELECT identity_key FROM media WHERE identity_key LIKE 'anilist:%'"
                                            " AND parent_id IS NULL AND merged_into IS NULL")]
        return {int(k[8:]) for k in keys if k[8:].isdigit()}

    async def anime_sources(self, request):
        return await self.anime.sources(request.path_params["anilist"], self._audio_q(request))

    async def anime_audio_tracks(self, request):
        aid = request.path_params["anilist"]
        tracks = await self.anime.audio_tracks(aid)
        return {"tracks": tracks, "selected": await run_in_threadpool(self._audio_language, aid)}

    def anime_audio_language(self, request, body):
        b = _obj(body, {"lang"}, {"lang"})
        lang = b["lang"]
        if lang is not None and (not isinstance(lang, str) or not AUDIO_LANG.fullmatch(lang)):
            raise BadRequest("lang must be a language code, or null for the default")
        with self.rw() as c:
            lib.set_audio_language(c, request.path_params["anilist"], lang)
        return {"ok": True, "selected": lang}

    def _audio_language(self, aid):
        with self.ro() as c:
            return lib.audio_language(c, aid)

    async def anime_episodes(self, request):
        sid = request.query_params.get("source") or None
        return await self.anime.episodes(request.path_params["anilist"], self._audio_q(request), sid)

    # ------------------------------------------------------------ movies & series (MovieBox bridge)
    def _states_of(self, c, base) -> dict:
        """Tracker state per movie / episode of one MovieBox-TUI title: {"movie" | "s<S>e<E>": state}."""
        rows = c.execute(
            "SELECT m.id, m.kind, m.identity_key, m.season_number, m.episode_number, mp.resume_position,"
            " mp.duration, mp.latest_completed, mp.watched, mp.completion_count, mp.coverage_seconds,"
            " mp.last_watched_at, mp.total_active_seconds FROM media m"
            " LEFT JOIN media_progress mp ON mp.media_id = m.id"
            " WHERE (m.identity_key = ? OR substr(m.identity_key, 1, ?) = ?) AND m.merged_into IS NULL",
            (base, len(base) + 2, base + ":s")).fetchall()
        out = {}
        for r in rows:
            if r["kind"] == "series" or (r["last_watched_at"] is None and r["resume_position"] is None
                                         and not r["watched"]):
                continue                  # no viewing recorded (e.g. removed from the history): no state
            # by number, not by key text: Drive / local episodes are keyed ":s4:e5", MovieBox-TUI ones ":s4e5"
            k = "movie" if r["identity_key"] == base or r["kind"] != "episode" else \
                f"s{r['season_number'] or 0}e{int(r['episode_number'] or 0)}"
            target = resume_target(r["resume_position"], bool(r["latest_completed"]), self.cfg.tracking.resume_completed)
            out[k] = {"media_id": r["id"], "resume_target": target, "resume_position": r["resume_position"],
                      "duration": r["duration"], "watched": bool(r["watched"]),
                      "completion_count": r["completion_count"] or 0,
                      "coverage": (r["coverage_seconds"] or 0) / r["duration"] if r["duration"] else 0,
                      "last_watched_at": r["last_watched_at"], "viewing_seconds": r["total_active_seconds"] or 0,
                      "elsewhere": None}
        return out

    def _sibling_titles(self, c, base, meta) -> list[tuple[str, str | None]]:
        """(identity key, provider) of the other sources' copies of a title: by its record when it was
        played here, else by what its page says (title, year, kind) - e.g. opened on 4KHDHub for the first time."""
        works = self._works(c)
        row = c.execute("SELECT id FROM media WHERE identity_key=? AND merged_into IS NULL", (base,)).fetchone()
        if row is not None and row["id"] in works.titles:
            ids = [m for m in works.members(row["id"]) if m != row["id"]]
        elif row is None and meta:
            ids = works.find(Title("series" if meta.get("series") else "movie", meta.get("title") or "",
                                   meta.get("year"), key_provider(base)))
        else:
            ids = []
        return [(works.titles[i].key, works.titles[i].provider) for i in ids]

    def _give_up(self) -> None:
        """The viewer left the player screen while something was still being looked for: do not open it after all."""
        for j in self.jobs.active():
            j._stopping = True
            if j._task is not None and not j._task.done():
                j.message = "player closed"
                j._task.cancel()

    def _same_video_titles(self, key) -> list[tuple[str, str]]:
        """(provider, subject) of the library's other copies of the film / show of `key`."""
        provider, subject, _, _ = parse_key(key)
        with self.ro() as c:
            found = self._sibling_titles(c, identity_key(provider, subject, 0, 0), None)
        return [(p[0], p[1]) for p in (parse_key(k) for k, _ in found) if p is not None]

    def _video_states(self, provider, subject, meta=None) -> dict:
        """This title's tracker state per movie / episode; where another source's copy of it was
        watched more recently, that state (marked "elsewhere": its provider) - newest wins, as in the tracker."""
        base = identity_key(provider, subject, 0, 0)
        with self.ro() as c:
            out = self._states_of(c, base)
            for other, other_provider in self._sibling_titles(c, base, meta):
                for k, st in self._states_of(c, other).items():
                    mine = out.get(k)
                    if mine is None or self._counts_more(st, mine):
                        out[k] = {**st, "elsewhere": other_provider or other.split(":", 1)[0]}   # drive / local
        return out

    def _counts_more(self, a: dict, b: dict) -> bool:
        """Two copies' states of one movie / episode: whether `a` is the one to show (the newest; a short peek
        does not take over from a real position or a completion - as library._resume_lead)."""
        def real(x):
            return bool(x["watched"]) or (x["resume_position"] or 0) >= self.cfg.tracking.resumable_min_seconds
        if real(a) != real(b):
            return real(a)
        return (a["last_watched_at"] or 0) > (b["last_watched_at"] or 0)

    def _video_resume(self, key, meta=None) -> float | None:
        """The tracker's resume point for one movie / episode (the same rule as `watch resume`), taken from
        whichever source's copy of it was watched most recently (durations permitting)."""
        parts = parse_key(key)
        with self.ro() as c:
            own = c.execute("SELECT id, duration FROM media WHERE identity_key = ? AND merged_into IS NULL",
                            (key,)).fetchone()
            ids = [own["id"]] if own else []
            if parts is not None:
                provider, subject, season, episode = parts
                tag = f":s{season}e{episode}" if season > 0 or episode > 0 else ""
                for other, _ in self._sibling_titles(c, identity_key(provider, subject, 0, 0), meta):
                    r = c.execute("SELECT id, duration FROM media WHERE identity_key = ? AND merged_into IS NULL",
                                  (other + tag,)).fetchone()
                    if r is not None and durations_compatible(own["duration"] if own else None, r["duration"]):
                        ids.append(r["id"])
            if not ids:
                return None
            # the film's / episode's Drive and local copies too (the work links them)
            ids += [m for m in self._same_item(c, ids[0])[1:] if m not in ids]
            best = self._newest_copy(c, ids)
            plan = actions.resume_plan(c, self.cfg, best if best is not None else ids[0])
        return plan.position if plan else None

    def _video_target(self, request, *, episode: bool):
        provider = request.query_params.get("provider", "moviebox")
        try:
            subject = valid_subject(provider, request.query_params.get("subject"))
        except VideoError as e:
            raise BadRequest(str(e)) from None
        if not episode:
            return provider, subject
        return provider, subject, _q_int(request, "season", 0, 0, 10000), _q_int(request, "episode", 0, 0, 100000)

    def video_status(self, request):
        return self.video.status()

    async def video_home(self, request):
        return await self._flushed(await self.video.home(_q_int(request, "page", 1, 1, 50)))

    async def video_search(self, request):
        q = (request.query_params.get("q") or "").strip()
        provider = request.query_params.get("provider", "moviebox")
        if provider not in VIDEO_PROVIDERS and provider != "all":
            raise BadRequest(PROVIDER_ERROR)
        if not q:
            return {"items": []}
        if len(q) > 200:
            raise BadRequest("search text is too long")
        if provider == "all":                    # every provider, hits grouped per film / show
            return await self._flushed(await self.video.search_all(q))
        return await self._flushed({"items": await self.video.search(provider, q, _q_int(request, "page", 1, 1, 50))})

    async def video_download(self, request, body):
        """Download a release (POST {release_id})."""
        b = _obj(body, {"release_id"}, {"release_id"})
        return 202, await self.video.download(_str(b["release_id"], "release_id", max_len=32))

    async def video_inspect(self, request):
        """What a release's file really holds (?release=<release id>), read from its first megabytes."""
        rid = request.query_params.get("release") or ""
        if not re.fullmatch(r"[a-z][0-9]{1,12}", rid):
            raise BadRequest("release must be a release id from a release list")
        return await self.video.inspect(rid)

    def video_downloads(self, request):
        """The downloads, all or one title's (?provider=&subject=)."""
        if request.query_params.get("subject"):
            return self.video.list_downloads(*self._video_target(request, episode=False))
        return self.video.list_downloads()

    async def video_download_resume(self, request, body):
        """Go on with a stopped or failed download (POST {download_id})."""
        b = _obj(body, {"download_id"}, {"download_id"})
        return 202, await self.video.resume_download(_str(b["download_id"], "download_id", max_len=32))

    async def video_download_cancel(self, request, body):
        b = _obj(body, {"download_id", "delete"}, {"download_id"})
        delete = b.get("delete", False)
        if not isinstance(delete, bool):
            raise BadRequest("delete must be true or false")
        did = _str(b["download_id"], "download_id", max_len=32)
        return await run_in_threadpool(self.video.cancel_download, did, delete)

    async def video_copies(self, request):
        """The same film / show on the other providers (its title page lists their releases too)."""
        return await self.video.copies(*self._video_target(request, episode=False))

    async def video_seasons(self, request):
        """Seasons and episodes the other copies of a show have (merged into its title page's list)."""
        return await self.video.copy_seasons(*self._video_target(request, episode=False))

    async def video_title(self, request):
        provider, subject = self._video_target(request, episode=False)
        out = await self.video.title(provider, subject)
        out["work_id"] = None if out.get("series") else await run_in_threadpool(
            self._film_work, identity_key(provider, subject, 0, 0))
        return await self._flushed(out)

    def _film_work(self, key: str) -> int | None:
        """The film page (work) of a MovieBox / 4KHDHub film's own record, if it has one."""
        with self.ro() as c:
            row = ident_mod.get_by_key(c, key)
            if row is None:
                return None
            mid = ident_mod.follow_merges(c, row["id"])
            kind = c.execute("SELECT kind FROM media WHERE id=?", (mid,)).fetchone()[0]
            return works_mod.work_of(c, mid) if kind == "movie" else None

    async def video_register(self, request, body):
        """Give a MovieBox / 4KHDHub film opened from Discover its record and film page, by the same identity
        rules as playing it: its provider key, then the works title / year / duration rules (an ambiguous
        match stays on its own and is flagged, never merged). So the film page is the same one History opens,
        and the provider's copy (with its own playback reference) is one of its sources. Idempotent."""
        b = _obj(body, {"provider", "subject"}, {"provider", "subject"})
        provider = b["provider"]
        if provider not in VIDEO_PROVIDERS:
            raise BadRequest(PROVIDER_ERROR)
        try:
            subject = valid_subject(provider, b["subject"])
        except VideoError as e:
            raise BadRequest(str(e)) from None
        d = await self.video.title(provider, subject)
        if d.get("series"):
            raise BadRequest("film pages are for films; this title is a series", 409, "not_a_film")
        return await run_in_threadpool(self._register_video, provider, subject, d)

    def _register_video(self, provider: str, subject: str, d: dict) -> dict:
        key = identity_key(provider, subject, 0, 0)
        with self.rw() as c, transaction(c):
            known = ident_mod.get_by_key(c, key)
            if known is not None:
                mid = ident_mod.follow_merges(c, known["id"])
            else:
                mid = ident_mod.resolve_moviebox(c, {"provider": provider, "subject_id": subject, "title": d.get("title"),
                                                     "release_year": d.get("year"), "stype": 1},
                                                 duration=_runtime_s(d.get("duration")))
            works_mod.sync(c, [mid])
            wid = works_mod.work_of(c, mid)
        if wid is None:
            raise BadRequest("this title has no film page", 409, "not_a_film")
        log.info("film opened from %s %s: media %s, work %s%s", provider, subject, mid, wid, "" if known else " (new record)")
        return {"media_id": mid, "work_id": wid, "created": known is None}

    # ------------------------------------------------------------ OlaMovies + My Drive
    def _title_query(self, request) -> tuple[str, int | None, int, int]:
        title = _str(request.query_params.get("title"), "title", max_len=200)
        year = _q_int(request, "year", 0, 0, 3000) or None
        return title, year, _q_int(request, "season", 0, 0, 1000), _q_int(request, "episode", 0, 0, 100000)

    def olamovies_files(self, request):
        title, year, season, episode = self._title_query(request)
        series = request.query_params.get("series") == "1"
        try:
            return self.ola.lookup(title, year, series, season, episode)
        except OlaError as e:
            raise BadRequest(f"OlaMovies: {e}", 502, "olamovies_failed") from None

    def _catalog(self, fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except CatalogError as e:
            raise BadRequest(str(e), e.status, e.code) from None

    def catalog_home(self, request):
        src = request.query_params.get("source") or None
        if src == "moviebox" or not self.catalog.configured:
            return {"configured": self.catalog.configured, "sources": self.catalog.sources(), "source": None, "rows": []}
        return {"configured": True, "sources": self.catalog.sources(), **self._catalog(self.catalog.home, src)}

    def catalog_title(self, request):
        """What a title officially consists of (seasons, episodes, synopsis): see Catalog.title_info."""
        q = request.query_params
        title, year = q.get("title", ""), q.get("year") or ""
        if not title or len(title) > 300:
            raise BadRequest("title is missing or too long")
        return self.catalog.title_info(title, int(year) if year.isdigit() and len(year) == 4 else None,
                                       q.get("series") == "1")

    @staticmethod
    def _kind(q, need=True):
        k = q.get("k") or None
        if k not in ("movie", "series") and (need or k):
            raise BadRequest("k must be movie or series")
        return k

    def catalog_spotlight(self, request):
        return self._catalog(self.catalog.spotlight, self._kind(request.query_params, need=False))

    def catalog_rows(self, request):
        k = self._kind(request.query_params)
        return {**self._catalog(self.catalog.kind_rows, k), "filters": self._catalog(self.catalog.filters, k)}

    def catalog_browse(self, request):
        q = request.query_params
        num = {n: int(v) if (v := q.get(n) or "").isdigit() and len(v) < 7 else None for n in ("genre", "rating", "service", "page")}
        lang = q.get("lang") or None
        if lang and not re.fullmatch(r"[a-z]{2}", lang):
            raise BadRequest("lang must be a two-letter language")
        return self._catalog(self.catalog.browse, self._kind(q), genre=num["genre"], year=q.get("year") or None, rating=num["rating"],
                             language=lang, service=num["service"], sort=q.get("sort") or "popular", page=min(max(num["page"] or 1, 1), 500))

    def catalog_looks(self, request):
        """Logos, wide artwork and trailers of up to 30 titles: ?q=[{"id":"tmdb:movie:1"},{"t":"Title","y":2020,"k":"series"}]."""
        try:
            asks = json.loads(request.query_params.get("q") or "")
        except ValueError:
            raise BadRequest("q is not valid JSON") from None
        if not isinstance(asks, list) or not 0 < len(asks) <= 30:
            raise BadRequest("q must list 1 to 30 titles")
        clean = []
        for a in asks:
            if not isinstance(a, dict):
                raise BadRequest("each title must be an object")
            if isinstance(a.get("id"), str):
                clean.append({"id": a["id"][:40]})
            elif isinstance(a.get("t"), str) and 0 < len(a["t"]) <= 300:
                y = a.get("y")
                clean.append({"t": a["t"], "y": y if isinstance(y, int) and 1870 < y < 2200 else None,
                              "k": "series" if a.get("k") == "series" else "movie"})
            else:
                raise BadRequest("each title needs an id, or a name (t)")
        return self.catalog.looks(clean)

    def catalog_status(self, request):
        return self.catalog.status()

    def catalog_remove(self, request, body):
        b = _obj(body or {}, {"which"}, {"which"})
        if b["which"] not in ("trakt", "tmdb"):
            raise BadRequest("which must be trakt or tmdb")
        return self._catalog_changed(self._catalog(self.catalog.remove, b["which"]))

    def catalog_search(self, request):
        q = request.query_params.get("q", "")
        if len(q) > 100:
            raise BadRequest("search is too long")
        return self._catalog(self.catalog.search, q, request.query_params.get("source") or None)

    def catalog_key(self, request, body):
        b = _obj(body or {}, {"key"}, {"key"})
        return self._catalog_changed(self._catalog(self.catalog.set_key, _str(b["key"], "key", max_len=1000)))

    def _catalog_changed(self, status):
        """The other devices get it too."""
        if sync_drive.connected(self.paths):
            self._sync_wanted()
        return status

    # ------------------------------------------------------------ history sync between devices
    def _sync(self, fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except sync.SyncError as e:
            raise BadRequest(str(e), 502 if e.code in ("offline", "failed") else 409, f"sync_{e.code}") from None

    def sync_status(self, request):
        dev, st = sync.device(self.paths), sync.status(self.paths)
        return {"connected": sync_drive.connected(self.paths), "device": {"name": dev["name"], "platform": dev["platform"]},
                "has_client": sync_drive.drive_client(self.paths) is not None, **sync_drive.flow_status(),
                "ok_at": st.get("ok_at"), "error": st.get("error"), "code": st.get("code") if st.get("error") else None,
                "clock_skew_s": st.get("clock_skew_s"), "skipped": len(st.get("skipped") or []),
                "devices": list((st.get("devices") or {}).values())}

    def sync_connect(self, request, body):
        b = _obj(body or {}, {"client_id", "client_secret"})
        url = self._sync(sync_drive.sign_in, self.paths,
                         _str(b.get("client_id"), "client_id", max_len=250, required=False) or None,
                         _str(b.get("client_secret"), "client_secret", max_len=120, required=False) or None,
                         on_done=self._sync_wanted)
        self.open_browser(url)
        return self.sync_status(request)

    def _sync_wanted(self):
        sync.kick(self.paths)
        self._ensure_daemon()

    def _keep_syncing(self):
        """The tracker does the syncing, but starts with a player and stops when idle: an open page keeps it going, so
        what was watched on the phone is here without playing something first."""
        if not self.start_daemon or time.monotonic() < self._sync_check_at:
            return
        self._sync_check_at = time.monotonic() + 60
        if sync_drive.connected(self.paths) and not daemon.status(self.paths)["running"]:
            threading.Thread(target=self._ensure_daemon, name="tracker-for-sync", daemon=True).start()

    def sync_code(self, request, body):
        """The sign-in as a code for another device: only ever shown on this PC's own screen, when asked for."""
        _obj(body or {}, set())
        return {"code": self._sync(sync_drive.pair_code, self.paths)}

    def sync_pair(self, request, body):
        b = _obj(body or {}, {"code"}, {"code"})
        self._sync(sync_drive.pair, self.paths, _str(b["code"], "code", max_len=3000))
        self._sync_wanted()
        return self.sync_status(request)

    def sync_now(self, request, body):
        _obj(body or {}, set())
        self._sync_wanted()
        return self.sync_status(request)

    def app_update_status(self, request):
        return self.updater.poll()

    def app_update_check(self, request, body):
        _obj(body or {}, set())
        return self.updater.check()

    def app_update_download(self, request, body):
        _obj(body or {}, set())
        return self._sync(self.updater.download)

    def sync_disconnect(self, request, body):
        _obj(body or {}, set())
        sync_drive.disconnect(self.paths)
        return self.sync_status(request)

    def _drive(self, fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except DriveError as e:
            raise BadRequest(str(e), e.status, e.code) from None

    def drive_status(self, request):
        st = self.drive.status()
        if st["connected"]:
            st["account"] = self.drive.account()
        return st

    def drive_connect(self, request, body):
        b = _obj(body or {}, {"client_id", "client_secret", "cancel", "reconnect"})
        if b.get("cancel") is True:
            return self._drive(self.drive.cancel)
        if b.get("reconnect") is True:
            return self._drive(self.drive.reconnect)
        cid = _str(b.get("client_id"), "client_id", max_len=250, required=False) or None
        secret = _str(b.get("client_secret"), "client_secret", max_len=120, required=False) or None
        return self._drive(self.drive.connect, cid, secret)

    def drive_disconnect(self, request, body):
        return self._drive(self.drive.disconnect)

    def _drive_source(self, file_id: str) -> tuple[str, str] | None:
        """(address on the local rclone server, frame cache key) of a Drive file, or None."""
        if not self.drive.connected():
            return None
        try:
            if self.drive.path_of(file_id) is None:
                self.drive.files()
            path, key = self.drive.path_of(file_id), self.drive.frame_key(file_id)
            return (self.drive.url_of(path), key) if path and key else None
        except DriveError:
            return None

    async def _drive_frame(self, file_id: str, duration: float | None = None) -> bytes | None:
        src = await run_in_threadpool(self._drive_source, file_id)
        return await self.frames.get(src[0], duration, key=src[1]) if src else None

    async def drive_thumb(self, request):
        """A frame of a Drive file (read over the local rclone server once, then cached)."""
        fid = request.path_params["file_id"]
        data = await self._drive_frame(fid) if re.fullmatch(r"[A-Za-z0-9_-]{10,64}", fid) else None
        if data is None:
            raise BadRequest("no frame preview", 404, "not_found")
        return Response(data, media_type="image/jpeg", headers=JPEG)

    def drive_storage(self, request):
        return self._drive(self.drive.storage)

    def drive_delete(self, request, body):
        b = _obj(body or {}, {"file_id", "permanent"})
        fid = _str(b.get("file_id"), "file_id", max_len=80)
        if not isinstance(b.get("permanent"), bool):
            raise BadRequest("permanent must be true or false", 400, "bad_request")
        return self._drive(self.drive.delete, fid, permanent=b["permanent"])

    def drive_allow_delete(self, request, body):
        return self._drive(self.drive.allow_delete)

    def drive_empty_trash(self, request, body):
        return self._drive(self.drive.empty_trash)

    def drive_files(self, request):
        files = self._drive(self.drive.files, fresh=request.query_params.get("fresh") == "1")
        return {"files": self._drive_states(files)}

    def drive_find(self, request):
        title, year, season, episode = self._title_query(request)
        if not self.drive.connected():
            return {"connected": False, "files": []}
        return {"connected": True, "files": self._drive_states(self._drive(self.drive.find, title, season, episode, year))}

    def _drive_rows(self, c, file_ids) -> dict:
        """file id -> the tracker's record of that Drive file (and its progress), for files played before."""
        ids = list(file_ids)
        if not ids:
            return {}
        rows = c.execute(
            "SELECT s.locator, m.id, mp.resume_position, mp.duration, mp.watched FROM media_source s"
            " JOIN media m ON m.id = s.media_id AND m.merged_into IS NULL"
            " LEFT JOIN media_progress mp ON mp.media_id = m.id"
            " WHERE s.kind='other' AND s.locator IN (%s) ORDER BY s.last_seen" % ",".join("?" * len(ids)),
            [f"drive:{i}" for i in ids]).fetchall()
        return {r["locator"].split(":", 1)[1]: r for r in rows}      # the newest record wins

    def _drive_states(self, files: list[dict]) -> list[dict]:
        """Each file with what the tracker knows of it (resume point, watched)."""
        with self.ro() as c:
            rows = self._drive_rows(c, [f["file_id"] for f in files])
            works = self._works(c) if rows else None
            out = []
            for f in files:
                r = rows.get(f["file_id"])
                art = None
                if r is not None:          # played before: the film's / show's poster, if one is known
                    m = c.execute("SELECT m.*, mp.* FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id"
                                  " WHERE m.id=?", (r["id"],)).fetchone()
                    if m is not None:
                        art = views.item(c, self.cfg, {**dict(m), "id": r["id"]}, works)["artwork"]
                out.append({**f, "position": r["resume_position"] if r else None, "duration": r["duration"] if r else None,
                            "watched": bool(r["watched"]) if r else False, "artwork": art,
                            "thumb": f"/api/v1/drive/thumb/{f['file_id']}"})
        return out

    def _play_drive(self, file_id: str, from_start: bool, media_id: int | None = None):
        path = self.drive.path_of(file_id)
        if path is None:
            # Played from a title page or Continue Watching: the list is not loaded yet (or stale).
            for fresh in (False, True):
                self._drive(lambda: self.drive.files(fresh=fresh))
                path = self.drive.path_of(file_id)
                if path is not None:
                    break
        if path is None:
            raise BadRequest("that file is no longer in your Drive (moved or deleted?); open My Drive", 404, "unknown_file")
        url = self._drive(self.drive.url_of, path)
        start, label = 0.0, path.rpartition("/")[2]
        with self.ro() as c:
            row = self._drive_rows(c, [file_id]).get(file_id)
            mid = media_id or (row["id"] if row is not None else None)
            if mid is not None:
                label = display_label(c, mid)
                if not from_start:
                    plan = actions.resume_plan(c, self.cfg, mid)
                    # watched half on MovieBox or a hub site -> the Drive copy continues there
                    start = self._film_resume(c, mid, plan.position if plan else 0.0)
        ident = launch.encode_identity({"src": "drive", "file_id": file_id, "path": path})
        job = self.jobs.start_local(url, start=start, label=label, target={"drive": {"file_id": file_id}},
                                    extra=[f"--script-opts-append=watchtracker-identity={ident}",
                                           f"--force-media-title={label}"])
        return (500 if job.state == "failed" else 202), job.dto()

    async def video_releases(self, request):
        return await self.video.releases(*self._video_target(request, episode=True))

    async def video_captions(self, request):
        rid = request.query_params.get("release") or ""
        if not rid or len(rid) > 32:
            raise BadRequest("release must be an id from the release list")
        return {"items": await self.video.captions(rid)}

    async def image(self, request):
        hit = await self.images.get(request.path_params["token"])
        if hit is None:
            raise BadRequest("no such image", 404, "not_found")
        data, ctype = hit
        return Response(data, media_type=ctype, headers=IMAGE_CACHE)

    def _art_keys(self, media_id: int) -> tuple[list[str], int | None]:
        """The artwork key of the show a media row belongs to (its series for an episode), then those of
        the other sources' copies of it and of the film itself (imdb:<id>); empty for an unknown id. Plus
        the work to look a poster up for when none of them has one (films only)."""
        with self.ro() as c:
            row = c.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
            if row is None:
                return [], None
            r = dict(row)
            show, key = views.show_of(c, r, media_id, r.get("identity_key"))
            works = self._works(c)
            keys = [key] + [works.titles[m].key for m in works.members(show["id"]) if m != show["id"] and m in works.titles]
            wid = works.work_id(show["id"])
            if wid is not None and works.imdb.get(wid):
                keys.append(f"imdb:{works.imdb[wid]}")
            film = c.execute("SELECT kind FROM work WHERE id=?", (wid,)).fetchone() if wid is not None else None
            return keys, wid if film is not None and film[0] == "movie" else None

    async def _work_art(self, wid: int) -> dict | None:
        """A film's own poster from its metadata (TMDb with a key, else the Wikipedia article's), identifying
        the film first if that is due. Remembered under imdb:<id>; a film with none is not asked again for a day."""
        try:
            ident = await run_in_threadpool(self._identity, wid)
        except BadRequest:
            return None
        if ident["status"] != "matched" or not ident.get("imdb_id"):
            return None
        key = f"imdb:{ident['imdb_id']}"
        if self.artwork.lookup(key) is None and not self.artwork.missing(key):
            try:
                poster, backdrop = await run_in_threadpool(self.metadata.artwork, ident)
            except MetadataError:
                poster = backdrop = None
            if poster or backdrop:
                self.artwork.remember(key, poster, backdrop)
            else:
                self.artwork.miss(key, 24 * 3600)
        return self.artwork.lookup(key)

    async def _resolve_art(self, key: str) -> dict | None:
        """_lookup_art, once per show at a time: a card's poster, banner and thumbnail ask together."""
        task = self._art_inflight.get(key)
        if task is None or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.get_running_loop().create_task(self._lookup_art(key))
            self._art_inflight[key] = task
            task.add_done_callback(lambda t: self._art_inflight.pop(key, None) if self._art_inflight.get(key) is t else None)
        return await asyncio.shield(task)

    async def _lookup_art(self, key: str) -> dict | None:
        """The poster / banner URLs of a show: the index, else AniList (batched) with anime-sh's own
        library copy as the fallback, else the MovieBox bridge's details. Failures are remembered briefly."""
        art = self.artwork
        if art.lookup(key) is None and not art.missing(key):
            parts = key.split(":", 2)
            if parts[0] == "anilist" and len(parts) == 2 and parts[1].isdigit():
                aid, definitive = int(parts[1]), True
                try:
                    got = (await self.anilist.covers([aid])).get(aid)
                    if got:
                        art.remember(key, got["poster"], got["banner"])
                except AniListError as e:
                    definitive = False
                    log.info("artwork for %s: AniList said %s", key, e)
                have = art.lookup(key)
                if have is None or not have["poster"]:
                    alt = await self.anime.cached_art(aid)
                    if alt:
                        art.remember(key, alt[0], alt[1] or (have or {}).get("banner"))
                if art.lookup(key) is None:
                    art.miss(key, 24 * 3600 if definitive else 600)
            elif parts[0] == "moviebox" and len(parts) == 3 and parts[1] in VIDEO_PROVIDERS and self.video.available:
                try:
                    await self.video.title(parts[1], parts[2])        # remembers the poster itself
                except VideoError as e:
                    log.info("artwork for %s: %s", key, e)
                    art.miss(key, 600)
                if art.lookup(key) is None and not art.missing(key):
                    art.miss(key, 3600)
        return art.lookup(key)

    async def art(self, request):
        """A show's poster (or ?v=banner) by any of its media ids. Lazy: the index fills as
        AniList / MovieBox answer, so a card costs one lookup the first time and a cached file after."""
        keys, wid = await run_in_threadpool(self._art_keys, request.path_params["media_id"])
        # Another source's copy already known: its poster, without asking anyone.
        e = self.artwork.lookup_any(keys)
        for k in keys:                      # else whichever source can say (its own first), else the film's metadata
            if e is not None:
                break
            if k and (k.startswith("anilist:") or k.startswith("moviebox:")):
                e = await self._resolve_art(k)
        if e is None and wid is not None:
            e = await self._work_art(wid)
        await run_in_threadpool(self.artwork.flush)
        if e is None:
            raise BadRequest("no artwork", 404, "not_found")
        v = request.query_params.get("v")
        url = (e["banner"] or e["poster"]) if v == "banner" else (e["poster"] or e["banner"])
        path = self.images.register(url, WIDE if v == "banner" else THUMB if v == "thumb" else POSTER)
        hit = await self.images.get(path.rsplit("/", 1)[1]) if path else None
        if hit is None:
            raise BadRequest("no artwork", 404, "not_found")
        return Response(hit[0], media_type=hit[1], headers=IMAGE_CACHE)

    def _now_playing(self, c) -> list[dict]:
        if self.player_host is not None:
            self.player_host.reap()          # a screen Android closed without a word is not "Now playing"
        self.web_host.reap()                 # nor a page that closed with YouTube's frame in it
        rows = c.execute(
            "SELECT s.id, s.media_id, s.source_app, s.launcher, s.started_at, s.last_position, s.last_position_at,"
            " s.duration, s.active_seconds, s.paused, i.pid FROM playback_session s"
            " LEFT JOIN player_instance i ON i.id = s.instance_id WHERE s.state = 'active'"
            " ORDER BY s.started_at DESC").fetchall()
        return [{**dict(r), "label": display_label(c, r["media_id"]) if r["media_id"] else None,
                 "responding": not (r["pid"] and self.player_host is None and player_ctl.window_hung(r["pid"]))}
                for r in rows]

    def now_playing(self, request):
        with self.ro() as c:
            return {"active": self._now_playing(c), "jobs": [j.dto() for j in self.jobs.recent()],
                    "at": int(time.time() * 1000)}

    def diagnostics(self, request):
        with self.ro() as c:
            counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                      for t in ("media", "playback_session", "completion", "watchlist", "ingest_error")}
            pending = c.execute("SELECT COUNT(*) FROM pending_reconciliation WHERE resolved_at IS NULL").fetchone()[0]
            version = schema_version(c)
            last_session = c.execute("SELECT MAX(started_at) FROM playback_session").fetchone()[0]
        self._keep_syncing()
        return {"version": __version__, "schema_version": version, "counts": counts, "pending": pending,
                "last_session_at": last_session, "daemon": daemon.status(self.paths),
                "synced_change_at": sync.status(self.paths).get("changed_at"),
                "server": {"pid": os.getpid(), "port": self.port, "uptime_s": round(time.time() - self.started_at),
                           "bind": "127.0.0.1"},
                "paths": {"root": str(self.paths.root), "database": str(self.paths.db),
                          "settings": str(self.settings.path), "logs": str(self.paths.logs)},
                "mpv": str(self.paths.mpv_exe), "mpv_present": self.paths.mpv_exe.exists(),
                "video": self.video.status()}
