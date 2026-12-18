"""YouTube in the website (desktop): search, shows (playlists), following them, and playing in our own mpv.

Everything goes through the yt-dlp that `watchtracker.ytdlp` keeps up to date: listings with `--flat-playlist -J`
(one request per page, no video is resolved), playback by mpv's ytdl_hook with that yt-dlp. A listing or a play that
works tells the updater the version works; one that fails tells it too (it may look for a fix or roll back).

A playlist is a show: its videos are episodes, numbered by "S01 E02" / "Episode 2" in their titles when most have one,
else by their place in the list. New episodes of followed shows come from YouTube's public RSS feeds (no key)."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from watchtracker import actions, launch, player_ctl, sync, yt_sync, ytdlp
from watchtracker.identity import get_by_key

from . import launcher, yt_signin

log = logging.getLogger("watchweb.youtube")

LIST_TIMEOUT_S = 40
SEARCH_TTL_S = 15 * 60
SHOW_TTL_S = 20 * 60
FEED_TTL_S = 60 * 60
MAX_EPISODES = 500
# Opened at the quality chosen last in the player (wt-player.json "yt_quality"), else 1080p: opens fast, decodes light.
# AV1 only when nothing else is there: heavier to decode, and VP9 / H.264 have hardware decoders nearly everywhere.
DEFAULT_QUALITY = 1080
SKIPS_TTL_S = 6 * 3600
SKIPS_WAIT_S = 1.5                     # a start waits this long for SponsorBlock, no longer
INFO_TTL_S = 45 * 60                   # how long a prepared answer's stream addresses are trusted (they last hours)
INFO_HELD = 4            # phone: answers kept in memory for videos about to be resumed
AUTO_HOLD_S = 3600       # a quality the player stepped down to for a slow connection is kept this long
INFO_KEEP = 20
_JAR_LOCK = threading.Lock()
CAPTIONS_KEEP = 60                        # caption files kept on the phone
CAPTION_TIMEOUT_S = 6                     # a start waits no longer than this for them
SKIP_LABELS = {"sponsor": "Sponsor", "selfpromo": "Self-promotion", "interaction": "Reminder"}
# mpv's defaults here (mpv.conf: a 512 MiB demuxer cache, no time limit) read a stream until that is full: at 1080p that
# is ten minutes or more of video fetched in the first minute, all wasted when the viewer stops early. A YouTube video is
# read a minute ahead, in steps (reading resumes when 20 s of it is left), and 24 MiB behind for short rewinds; at 4K the
# byte cap (96 MiB, about 30 s) binds first. The phone's player is bounded already (50-120 s and a byte cap).
BUFFER_ARGS = ["--cache=yes", "--cache-secs=60", "--demuxer-readahead-secs=60", "--demuxer-hysteresis-secs=20",
               "--demuxer-max-bytes=96MiB", "--demuxer-max-back-bytes=24MiB"]
CAPTIONS = "en,hi"                        # YouTube's captions (its own or automatic) in these languages, when there are


def format_for(height: int) -> str:
    return f"bv*[height<={height}][vcodec!^=av01]+ba/bv*[height<={height}]+ba/b[height<={height}]/b"
VIDEO_ID = re.compile(r"^[\w-]{11}$")
LIST_ID = re.compile(r"^[\w-]{10,64}$")
_SE = re.compile(r"\bS(?:eason)?\s*0*(\d{1,2})\s*[-_.:|]?\s*E(?:p(?:isode)?)?\.?\s*0*(\d{1,4})\b", re.I)
_EP = re.compile(r"\b(?:Episode|Ep|Epi)\.?\s*[-#:]?\s*0*(\d{1,4})\b", re.I)
_SEP = " -–—|:·,.#"
ATOM = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015", "media": "http://search.yahoo.com/mrss/"}
CHANNEL_ID = re.compile(r"^UC[\w-]{22}$")
MAX_CHANNELS = 1000
# Age-restricted videos need a signed-in account: the cookies of a spare one, given on the YouTube page. Only YouTube's
# own cookies are kept, and they are used only for a video YouTube has refused without them.
_AGE = re.compile(r"(?i)confirm your age|age[- ]restricted")
_LOGIN_COOKIES = {"SID", "__Secure-3PSID", "SAPISID", "__Secure-3PAPISID"}
AGE_NEEDS_SIGN_IN = "This video is age-restricted. To play it here, sign in a spare account: YouTube page, Manage."
AGE_SIGN_IN_FAILED = "This video is age-restricted and the saved sign-in did not work. Please sign in again."
AGE_ON_PHONE = "This video is age-restricted. To play it here, sign in a spare account: YouTube page, Manage."
CHANNEL_PAGE = 30


class Unavailable(Exception):
    """YouTube could not be reached or listed (the text is for logs)."""


def parse_episodes(show: str, entries: list[dict]) -> list[dict]:
    """Episodes from a playlist's flat entries: numbered from the titles when most say so, else by position."""
    rows = []
    for e in entries:
        vid = e.get("id")
        if not isinstance(vid, str) or not VIDEO_ID.match(vid) or e.get("title") in ("[Private video]", "[Deleted video]"):
            continue
        rows.append(e)
    found = []
    for e in rows:
        t = e.get("title") or ""
        m = _SE.search(t)
        if m:
            found.append((int(m.group(1)), int(m.group(2)), m))
            continue
        m = _EP.search(t)
        found.append((1, int(m.group(1)), m) if m else None)
    numbered = [f for f in found if f]
    use = len(numbered) >= max(2, 0.6 * len(rows)) and len({f[:2] for f in numbered}) == len(numbered)
    out = []
    for i, e in enumerate(rows):
        f = found[i] if use else None
        season, number = (f[0], f[1]) if f else (1, None)
        out.append({"id": e["id"], "season": season, "episode": number, "name": episode_name(show, e.get("title") or "", f[2] if f else None),
                    "title": e.get("title") or "", "duration": e.get("duration") if isinstance(e.get("duration"), (int, float)) else None,
                    "thumb": thumb(e)})
    if use:                             # in episode order; the unnumbered ones (a trailer, a special) after them
        numbered_out = sorted((x for x in out if x["episode"] is not None), key=lambda x: (x["season"], x["episode"]))
        last = numbered_out[-1] if numbered_out else {"season": 1, "episode": 0}
        extra = [x for x in out if x["episode"] is None]
        for k, x in enumerate(extra, 1):
            x["season"], x["episode"] = last["season"], last["episode"] + k
        out = numbered_out + extra
    else:
        for k, x in enumerate(out, 1):
            x["episode"] = k
    return out


def episode_name(show: str, title: str, m: re.Match | None) -> str:
    t = title
    if m is not None:
        t = t[:m.start()] + " " + t[m.end():]
    if show:
        t = re.sub(re.escape(show), " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(_SEP + " ")
    return t or title


def thumb(e: dict) -> str | None:
    """The widest picture a listing gives, else the video's standard one."""
    ts = [t for t in e.get("thumbnails") or [] if isinstance(t, dict) and isinstance(t.get("url"), str)]
    if ts:
        return max(ts, key=lambda t: t.get("width") or 0)["url"]
    vid = e.get("id")
    return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if isinstance(vid, str) and VIDEO_ID.match(vid) else None


class YouTube:
    def __init__(self, paths, cfg, jobs, images, ro, *, transport=None, artwork=None, player_host=None, web_host=None):
        self.paths, self.cfg, self.jobs, self.images, self.ro = paths, cfg, jobs, images, ro
        self.session_eof = None            # set by the app: whether a playback session ran to the end
        self.artwork = artwork             # pictures for Continue Watching / History, by the show's key
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._store = paths.data / "web" / "youtube.json"
        self._get = transport or _http_get
        self._tasks: set[asyncio.Task] = set()
        self.player_host = player_host     # the phone's own player screen (None: mpv on the computer)
        self.web_host = web_host           # the page's YouTube frame: the way out when our players cannot open a video
        self.in_process = sys.platform != "win32"      # Android cannot start a second Python: yt-dlp is imported
        self._checked = False
        given = os.environ.get("WATCHWEB_HANDOFF_DIR")     # the phone: where a computer leaves a sign-in over USB
        self.handoff = Path(given) / "youtube-cookies.txt" if given else None
        self.cookie_file = paths.data / "web" / "youtube-cookies.txt"
        self._restricted: set[str] = set(self._load().get("age_restricted") or [])   # refused without a sign-in
        self.info_dir = paths.cache / "yt-info"       # answers prepared before a video is clicked
        self._preparing: dict[str, threading.Event] = {}
        self._infos: dict[str, tuple[float, dict]] = {}      # the phone's prepared answers (kept in memory)
        self._signing_in, self._sign_in_error = False, None

    # ------------------------------------------------------------------ yt-dlp listings
    def _list(self, target: str, *extra: str) -> dict:
        if self.in_process:
            return self._extract(["--flat-playlist", "--ignore-config", *extra, target], "list")
        cmd = ytdlp.command(self.paths)
        if cmd is None:
            raise Unavailable("no yt-dlp")
        version = ytdlp.program(self.paths)[1]
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        try:
            r = subprocess.run([*cmd, "-J", "--flat-playlist", "--no-warnings", "--ignore-config", *extra, target],
                               capture_output=True, timeout=LIST_TIMEOUT_S, **flags)
        except subprocess.TimeoutExpired as e:
            raise Unavailable(f"yt-dlp took over {LIST_TIMEOUT_S}s for {target}") from e
        if r.returncode != 0:
            why = r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["?"]
            self._failed(version, why[0], "list")
            raise Unavailable(f"yt-dlp {target}: {why[0][:300]}")
        ytdlp.report_success(self.paths, version)
        return json.loads(r.stdout.decode("utf-8", "replace"))

    def take_handoff(self) -> None:
        """A sign-in sent from the computer (scripts\\Send-SignInToPhone.ps1): kept privately, the file deleted."""
        f = self.handoff
        try:
            if f is None or not f.is_file():
                return
            self.set_cookies(f.read_text(encoding="utf-8")[:200_000] or "none")
            log.info("youtube: took the sign-in sent from the computer")
        except (OSError, ValueError) as e:
            log.warning("youtube: the sign-in that was sent cannot be used: %s", e)
        with contextlib.suppress(OSError):
            f.unlink()

    def _extract(self, argv: list[str], why: str) -> dict:
        """yt-dlp inside this process (the phone): a listing, or a video's formats."""
        try:
            info, version = ytdlp.extract(self.paths, argv)
        except ytdlp.Failed as e:
            self._failed(ytdlp.program(self.paths)[1], str(e), why)
            raise Unavailable(f"yt-dlp: {str(e)[:300]}") from None
        except Exception as e:  # noqa: BLE001 - no archive, an import that fails: not this video's fault
            log.warning("yt-dlp in process: %s", e)
            raise Unavailable(f"yt-dlp could not run: {e}") from None
        ytdlp.report_success(self.paths, version)
        if not self._checked:                 # the phone looks for a newer yt-dlp once YouTube is used there
            self._checked = True
            ytdlp.home(self.paths).mkdir(parents=True, exist_ok=True)
            ytdlp.maybe_check(self.paths)
        return info

    def _failed(self, version: str, why: str, what: str) -> None:
        """yt-dlp said no: an error of its own (not the network's) may mean YouTube changed and a fix is due."""
        if "ERROR" in why and not _AGE.search(why) and not re.search(r"(?i)unable to download|timed out|getaddrinfo|network|unavailable|private", why):
            ytdlp.report_failure(self.paths, version, what)

    def _cached(self, key: str, ttl: float, make):
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = make()
        with self._lock:
            self._cache[key] = (time.time(), value)
            if len(self._cache) > 200:
                for k, _ in sorted(self._cache.items(), key=lambda kv: kv[1][0])[:50]:
                    self._cache.pop(k, None)
        return value

    def _img(self, url: str | None) -> str | None:
        return self.images.register(url) if url else None

    # ------------------------------------------------------------------ search
    async def search(self, q: str) -> dict:
        """Shows (playlists) and videos for `q`, both lists asked at once."""
        def shows():
            url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": q, "sp": "EgIQAw=="})
            return self._cached(f"sp:{q}", SEARCH_TTL_S, lambda: self._list(url, "--playlist-end", "12"))

        def videos():
            return self._cached(f"sv:{q}", SEARCH_TTL_S, lambda: self._list(f"ytsearch20:{q}"))
        got = await asyncio.gather(asyncio.to_thread(shows), asyncio.to_thread(videos), return_exceptions=True)
        for g in got:
            if isinstance(g, Exception):
                log.info("youtube search %r: %s", q, g)
        if all(isinstance(g, Exception) for g in got):
            raise Unavailable("search failed")
        sp, sv = (g if isinstance(g, dict) else {} for g in got)
        follows = self._load()["follows"]
        out_shows = [{"list": e["id"], "title": e.get("title") or "", "channel": e.get("channel") or e.get("uploader"),
                      "thumb": self._img(thumb(e)), "following": e["id"] in follows}
                     for e in sp.get("entries") or [] if isinstance(e.get("id"), str) and LIST_ID.match(e["id"])]
        out_videos = [self._video(e) for e in sv.get("entries") or []
                      if isinstance(e.get("id"), str) and VIDEO_ID.match(e["id"]) and e.get("live_status") not in ("is_live", "is_upcoming")]
        return {"shows": out_shows, "videos": self._with_progress(out_videos)}

    def _video(self, e: dict) -> dict:
        return {"id": e["id"], "title": e.get("title") or "", "channel": e.get("channel") or e.get("uploader"),
                "duration": e.get("duration") if isinstance(e.get("duration"), (int, float)) else None,
                "views": e.get("view_count") if isinstance(e.get("view_count"), int) else None, "thumb": self._img(thumb(e))}

    # ------------------------------------------------------------------ a show
    def _playlist(self, list_id: str) -> dict:
        return self._cached(f"pl:{list_id}", SHOW_TTL_S, lambda: self._list(
            f"https://www.youtube.com/playlist?list={list_id}", "--playlist-end", str(MAX_EPISODES)))

    async def show(self, list_id: str) -> dict:
        d = await asyncio.to_thread(self._playlist, list_id)
        title = d.get("title") or ""
        eps = parse_episodes(title, d.get("entries") or [])
        thumbs = d.get("thumbnails") or []
        art = thumbs[-1]["url"] if thumbs and isinstance(thumbs[-1], dict) else (eps[0]["thumb"] if eps else None)
        with self._txn():
            store = self._load()
            f = store["follows"].get(list_id)
            if f is not None:              # opened: what is listed is not new any more
                f["known"] = _known(f.get("known"), [e["id"] for e in eps])
                f["new"] = []
                self._save(store)
        episodes = [{**e, "thumb": self._img(e["thumb"])} for e in eps]
        return {"list": list_id, "title": title, "channel": d.get("channel") or d.get("uploader"),
                "description": (d.get("description") or "").strip()[:1200], "art": self._img(art),
                "following": f is not None, "episodes": self._with_progress(episodes)}

    def _with_progress(self, items: list[dict]) -> list[dict]:
        """Where the viewer is in each video (seconds, finished), from the tracker."""
        if not items:
            return items
        keys = {f"youtube:{x['id']}": x for x in items}
        with self.ro() as c:
            rows = c.execute(
                "SELECT m.id, m.identity_key, m.duration, p.resume_position, p.latest_completed FROM media m"
                " LEFT JOIN media_progress p ON p.media_id = m.id"
                f" WHERE m.identity_key IN ({','.join('?' * len(keys))})", list(keys)).fetchall()
        for r in rows:
            x = keys[r["identity_key"]]
            x["media_id"] = r["id"]
            x["position"] = r["resume_position"] or 0
            if not x.get("duration") and r["duration"]:
                x["duration"] = r["duration"]             # a listing that gives none (a channel's feed): the tracker knows
            x["watched"] = bool(r["latest_completed"])
        return items

    # ------------------------------------------------------------------ following
    def _load(self) -> dict:
        return yt_sync.load(self._store.parent)

    def _save(self, d: dict) -> None:
        yt_sync.save(self._store.parent, d)

    @contextlib.contextmanager
    def _txn(self):
        """Read-change-write of youtube.json: one at a time here, and against the history sync (another process on a
        computer) that merges other devices' changes into the same file."""
        with self._lock, yt_sync.lock(self._store.parent):
            yield

    def _changed(self) -> None:
        """What is followed changed: the other devices should hear of it soon (history sync, if it is set up)."""
        try:
            sync.kick(self.paths)
        except OSError as e:
            log.debug("sync kick: %s", e)

    async def follow(self, list_id: str, on: bool) -> dict:
        if on:
            d = await asyncio.to_thread(self._playlist, list_id)
            eps = parse_episodes(d.get("title") or "", d.get("entries") or [])
            with self._txn():
                store = self._load()
                yt_sync.put(store, "follows", list_id, {
                    "title": d.get("title") or "", "channel": d.get("channel") or d.get("uploader"),
                    "thumb": thumb({"thumbnails": d.get("thumbnails")}) or (eps[0]["thumb"] if eps else None),
                    "added": int(time.time()), "known": [e["id"] for e in eps][-MAX_EPISODES:],
                    "new": [], "checked": int(time.time())})
                self._save(store)
        else:
            with self._txn():
                store = self._load()
                yt_sync.drop(store, "follows", list_id)
                self._save(store)
        self._changed()
        return {"list": list_id, "following": on}

    async def following(self) -> dict:
        """Followed shows, with the episodes that appeared since they were last opened (from the RSS feeds)."""
        store = self._load()
        due = [k for k, f in store["follows"].items() if time.time() - (f.get("checked") or 0) > FEED_TTL_S]
        if due:
            got = await asyncio.gather(*(asyncio.to_thread(self._feed, k) for k in due), return_exceptions=True)
            with self._txn():
                store = self._load()
                for k, ids in zip(due, got):
                    f = store["follows"].get(k)
                    if f is None or isinstance(ids, Exception):
                        if isinstance(ids, Exception):
                            log.info("youtube feed %s: %s", k, ids)
                        continue
                    if "known" not in f:               # followed on another device: what is there now is not new here
                        f["known"] = list(ids)[-MAX_EPISODES:]
                    known = set(f.get("known") or [])
                    f["new"] = [v for v in ids if v not in known][:20]
                    f["checked"] = int(time.time())
                self._save(store)
        out = [{"list": k, "title": f.get("title") or "", "channel": f.get("channel"), "thumb": self._img(f.get("thumb")),
                "new": len(f.get("new") or [])} for k, f in store["follows"].items()]
        out.sort(key=lambda x: (-x["new"], x["title"].lower()))
        return {"items": out}

    # ------------------------------------------------------------------ subscriptions (channels)
    def import_subscriptions(self, text: str) -> dict:
        """Channels from Google Takeout's subscriptions.csv (YouTube > subscriptions), an OPML export, or plain channel
        addresses: added to the ones already here. No account is involved: uploads come from public feeds."""
        found: dict[str, str] = {}
        for line in text.splitlines():
            for cid in re.findall(r"\b(UC[\w-]{22})\b", line):
                title = ""
                cells = [c.strip().strip('"') for c in line.split(",")]
                if len(cells) >= 3 and cells[0] == cid:           # Takeout: Channel Id, Channel Url, Channel Title
                    title = ",".join(cells[2:]).strip().strip('"')
                m = re.search(r'(?:text|title)="([^"]+)"', line)    # OPML
                found.setdefault(cid, title or (m.group(1) if m else ""))
        with self._txn():
            store = self._load()
            subs = store["subs"]
            new = [c for c in found if c not in subs]
            for c in new[:max(0, MAX_CHANNELS - len(subs))]:
                yt_sync.put(store, "subs", c, {"title": found[c], "added": int(time.time())})
            self._save(store)
        if new:
            self._changed()
        return {"added": len(new), "channels": len(store["subs"])}

    async def subscribe(self, channel: str) -> dict:
        """A channel by its address (/channel/UC..., /@handle, a video of it) or @handle."""
        channel = channel.strip()
        m = re.search(r"\b(UC[\w-]{22})\b", channel)
        if m:
            target = f"https://www.youtube.com/channel/{m.group(1)}/videos"
        elif re.match(r"^@[\w.\-]{3,100}$", channel):
            target = f"https://www.youtube.com/{channel}/videos"
        elif re.match(r"^https://(www\.|m\.)?youtube\.com/@[\w.\-]{3,100}", channel):
            target = channel.split("?")[0].rstrip("/") + ("" if channel.rstrip("/").endswith("/videos") else "/videos")
        else:
            raise ValueError("not a YouTube channel")
        d = await asyncio.to_thread(lambda: self._list(target, "--playlist-end", "1"))
        cid = d.get("channel_id") or d.get("uploader_id")
        if not isinstance(cid, str) or not CHANNEL_ID.match(cid):
            raise Unavailable(f"no channel id for {channel}")
        with self._txn():
            store = self._load()
            yt_sync.put(store, "subs", cid, {"title": d.get("channel") or d.get("uploader") or d.get("title") or "",
                                             "avatar": avatar_of(d) or store["subs"].get(cid, {}).get("avatar"),
                                             "added": int(time.time())})
            self._save(store)
        self._changed()
        return {"channel": cid, "title": store["subs"][cid]["title"]}

    def unsubscribe(self, channel: str) -> dict:
        with self._txn():
            store = self._load()
            yt_sync.drop(store, "subs", channel)
            self._save(store)
        self._changed()
        return {"channel": channel, "subscribed": False}

    async def _feeds(self, ids: list[str]) -> dict[str, list[dict]]:
        sem = asyncio.Semaphore(8)

        async def one(cid):
            async with sem:
                try:
                    return await asyncio.to_thread(self._cached, f"ch:{cid}", FEED_TTL_S, lambda: self._channel_feed(cid))
                except Exception as e:  # noqa: BLE001 - one channel's feed failing hides only its videos
                    log.info("youtube channel feed %s: %s", cid, e)
                    return []
        return dict(zip(ids, await asyncio.gather(*(one(c) for c in ids))))

    def _upload(self, v: dict) -> dict:
        return {**v, "thumb": self._img(v["thumb"])}

    async def subscriptions(self) -> dict:
        """The channels: each with its profile picture and how many videos came in the last week (from the public feeds,
        whose 15 entries are enough for that; a channel's own page pages through all of its uploads)."""
        subs = self._load().get("subs") or {}
        feeds = await self._feeds(list(subs))
        await self._fill_avatars(subs)
        week = time.time() - 7 * 86400
        channels = []
        for cid, f in subs.items():
            vs = feeds.get(cid) or []
            latest = max((v["published"] for v in vs), default="")
            channels.append({"channel": cid, "title": f.get("title") or (vs[0]["channel"] if vs else cid),
                             "avatar": self._img(f.get("avatar")) if f.get("avatar") else None,
                             "new": sum(1 for v in vs if _when(v["published"]) > max(week, f.get("seen") or 0)), "latest": latest})
        channels.sort(key=lambda c: c["latest"], reverse=True)          # the most recently active first
        return {"channels": channels}

    async def _fill_avatars(self, subs: dict, limit: int = 12) -> None:
        """Channels added before avatars were kept (or by an import, which names no picture) get theirs, a few per visit."""
        missing = [c for c, f in subs.items() if not f.get("avatar")][:limit]
        if not missing:
            return
        sem = asyncio.Semaphore(4)

        async def one(cid):
            async with sem:
                try:
                    d = await asyncio.to_thread(self._list, f"https://www.youtube.com/channel/{cid}", "--playlist-items", "0")
                    return cid, avatar_of(d), d.get("channel") or d.get("uploader")
                except Exception as e:  # noqa: BLE001 - the page shows a placeholder until a later visit finds it
                    log.info("youtube avatar %s: %s", cid, e)
                    return cid, None, None
        got = await asyncio.gather(*(one(c) for c in missing))
        with self._txn():
            store = self._load()
            for cid, url, name in got:
                e = store["subs"].get(cid)
                if e is not None and url:
                    e["avatar"] = url                      # not a change of the subscription: its time stays
                    if not e.get("title") and name:
                        e["title"] = name
            self._save(store)
        for cid, url, name in got:
            if url and cid in subs:
                subs[cid]["avatar"] = url

    async def channel(self, cid: str, page: int = 0) -> dict:
        """A page (30) of one channel's uploads, newest first, from its "long videos" list (UULF...: no Shorts), which
        yt-dlp reads from any depth. `more`: there is a next page."""
        subs = self._load().get("subs") or {}
        if cid not in subs:
            raise Unavailable("not a subscribed channel")
        page = max(0, min(page, 400))
        if page == 0:                                  # opening a channel is seeing what is new in it (this device only)
            with self._txn():
                store = self._load()
                if cid in store["subs"]:
                    store["subs"][cid]["seen"] = int(time.time())
                    self._save(store)
        lo, hi = page * CHANNEL_PAGE + 1, (page + 1) * CHANNEL_PAGE
        d = await asyncio.to_thread(lambda: self._cached(
            f"chp:{cid}:{page}", SHOW_TTL_S, lambda: self._list(
                f"https://www.youtube.com/playlist?list=UULF{cid[2:]}", "--playlist-items", f"{lo}-{hi}")))
        entries = [e for e in d.get("entries") or [] if isinstance(e.get("id"), str) and VIDEO_ID.match(e["id"])]
        total = d.get("playlist_count") if isinstance(d.get("playlist_count"), int) else None
        videos = [{**self._video(e), "channel_id": cid} for e in entries]
        return {"channel": cid, "title": subs[cid].get("title") or d.get("channel") or cid, "page": page,
                "avatar": self._img(subs[cid].get("avatar")) if subs[cid].get("avatar") else None, "total": total,
                "videos": self._with_progress(videos), "more": len(entries) >= CHANNEL_PAGE and (total is None or hi < total)}

    def _channel_feed(self, cid: str) -> list[dict]:
        # The channel's long-videos list (UULF...): its 15 newest without Shorts, which can fill a channel's own feed.
        try:
            raw = self._get(f"https://www.youtube.com/feeds/videos.xml?playlist_id=UULF{cid[2:]}")
        except urllib.error.HTTPError:
            raw = self._get(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
        root = ET.fromstring(raw)
        author = root.findtext("a:author/a:name", "", ATOM) or root.findtext("a:title", "", ATOM)
        out = []
        for e in root.iterfind("a:entry", ATOM):
            vid = e.findtext("yt:videoId", "", ATOM)
            if not VIDEO_ID.match(vid or "") or "/shorts/" in (e.find("a:link", ATOM).get("href", "") if e.find("a:link", ATOM) is not None else ""):
                continue
            stats = e.find("media:group/media:community/media:statistics", ATOM)
            views = stats.get("views") if stats is not None else None
            out.append({"id": vid, "title": e.findtext("a:title", "", ATOM), "channel": author, "channel_id": cid,
                        "published": e.findtext("a:published", "", ATOM), "duration": None,
                        "views": int(views) if views and views.isdigit() else None,
                        "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"})
        return out

    def _feed(self, list_id: str) -> list[str]:
        raw = self._get(f"https://www.youtube.com/feeds/videos.xml?playlist_id={list_id}")
        root = ET.fromstring(raw)
        return [v.text for v in root.iterfind("a:entry/yt:videoId", ATOM) if v.text and VIDEO_ID.match(v.text)]

    # ------------------------------------------------------------------ playing
    async def play(self, video: str, list_id: str | None = None, *, from_start: bool = False, media_id: int | None = None,
                   embed: bool = False):
        """Our own player (mpv / the phone's screen); `embed`: YouTube's frame in the page instead, tracked the same."""
        ep, eps, show, art = None, [], "", None
        if list_id:
            try:
                d = await asyncio.to_thread(self._playlist, list_id)
                show = d.get("title") or ""
                eps = parse_episodes(show, d.get("entries") or [])
                ep = next((e for e in eps if e["id"] == video), None)
                art = thumb({"thumbnails": d.get("thumbnails")}) or (ep or {}).get("thumb")
            except Unavailable as e:
                log.info("youtube play %s: no list (%s); playing the video alone", video, e)
        if ep is None:
            list_id, eps = None, []
        if self.artwork is not None:
            self.artwork.remember(f"youtube:list:{list_id}" if ep is not None else f"youtube:{video}",
                                  art or f"https://i.ytimg.com/vi/{video}/hqdefault.jpg")
        start, ident, label = await asyncio.to_thread(self._prepare, video, list_id, show, ep, from_start, media_id)
        if not embed and video in self._restricted:
            await asyncio.to_thread(self.take_handoff)
            if not self.signed_in():                     # known to be refused: ask for the sign-in without trying first
                job = self.jobs.register(kind="youtube", target={"youtube": {"video": video, "list": list_id}},
                                         label=label, start=start, state="failed")
                self._refuse(job, self._sign_in_message(AGE_NEEDS_SIGN_IN))
                return job
        if embed and self.web_host is not None:
            return await self._start_embed(video, list_id, eps, ep, start, ident, label)
        if self.player_host is not None:
            return await self._start_native(video, list_id, eps, ep, start, ident, label)
        loop = asyncio.get_running_loop()
        again = (lambda j: asyncio.run_coroutine_threadsafe(self._episodes(j, show, list_id, eps, ep), loop)) if ep is not None else None
        job = await asyncio.to_thread(self._start, video, list_id, ep, start, ident, label, again)
        if ep is not None and job.state != "failed":
            self._spawn(self._episodes(job, show, list_id, eps, ep))
        return job

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _label(self, show: str, ep: dict | None, title: str) -> str:
        if ep is None:
            return title
        return f"{show} · S{ep['season']} E{ep['episode']:g} · {ep['name']}"[:200]

    def _prepare(self, video: str, list_id: str | None, show: str, ep: dict | None, from_start: bool, media_id: int | None):
        """(where to start, the tracker's identity, the label) for a video."""
        start, title = 0.0, (ep or {}).get("title") or self.video_title(video)
        with self.ro() as c:
            row = get_by_key(c, f"youtube:{video}")
            mid = media_id or (row["id"] if row is not None else None)
            if mid is not None:
                plan = actions.resume_plan(c, self.cfg, mid, from_start=from_start)
                start = plan.position if plan else 0.0
                if not title:
                    alias = c.execute("SELECT alias FROM media_alias WHERE media_id=? ORDER BY rowid DESC LIMIT 1", (mid,)).fetchone()
                    title = (alias[0] if alias else None) or (row["title"] if row is not None else "")
        ident = {"src": "youtube", "video": video, "title": title}
        if ep is not None:
            ident.update({"list": list_id, "show": show, "season": ep["season"], "episode": ep["episode"]})
        return start, ident, self._label(show, ep, title) or "YouTube"

    def _start(self, video: str, list_id: str | None, ep: dict | None, start: float, ident: dict, label: str,
               relaunched=None):
        """`relaunched(job)`: the player was opened a second time (signed in, for an age-restricted video)."""
        url = f"https://www.youtube.com/watch?v={video}"
        signed_in = video in self._restricted and self.signed_in()
        version = ytdlp.program(self.paths)[1]
        job = self.jobs.start_local(url, start=start, label=label, target={"youtube": {"video": video, "list": list_id}},
                                    extra=self._mpv_extra(video, ident, label, signed_in))
        if job.state == "failed":
            return job

        def worked():
            ytdlp.report_success(self.paths, version)

        def give_up(code):
            what = ytdlp.report_failure(self.paths, version, "play")
            log.info("job %s: YouTube video %s did not open (mpv exit %s); updater: %s", job.id, video, code, what)
            job.state, job.message = "failed", "This video could not be opened. Please try again in a moment."
            if self.web_host is not None:
                job.embed = {"fallback": True}

        def refused(message):                  # age-restricted: YouTube's frame cannot play it either
            self._refuse(job, message)

        def signed_in_failed(code):
            if self.age_restricted(video, signed_in=True):
                self._end_sign_in()                # YouTube ended it: the next start asks for a new one at once
                refused(AGE_SIGN_IN_FAILED)
            else:
                give_up(code)

        def diagnose(code):
            if not self.age_restricted(video):
                give_up(code)
                return
            self._remember_restricted(video)
            if not self.signed_in():
                refused(self._sign_in_message(AGE_NEEDS_SIGN_IN))
                return
            log.info("job %s: YouTube video %s is age-restricted; opening it signed in", job.id, video)
            job._on_open_failed = signed_in_failed
            if self.jobs.relaunch(job, url, start=start, extra=self._mpv_extra(video, ident, label, True)) and relaunched:
                relaunched(job)

        def failed(code):                      # on the thread that watches every job: the question is asked elsewhere
            threading.Thread(target=diagnose, args=(code,), name="youtube-diagnose", daemon=True).start()
        job._on_playing, job._on_open_failed = worked, signed_in_failed if signed_in else failed
        return job

    @staticmethod
    def _refuse(job, message: str) -> None:
        job.state, job.message, job.sign_in = "failed", message, True

    def _mpv_extra(self, video: str, ident: dict, label: str, signed_in: bool) -> list[str]:
        # Signed in, yt-dlp needs the JavaScript engine from the start.
        extra = [*ytdlp.mpv_args(self.paths, js=signed_in),
                 # yt-dlp's own cache (YouTube's player code, solved puzzles), kept in the project.
                 "--ytdl-raw-options-remove=no-cache-dir",
                 f"--ytdl-raw-options-append=cache-dir={self.paths.cache / 'yt-dlp'}", f"--ytdl-format={format_for(self._quality())}",
                 "--ytdl-raw-options-append=write-auto-subs=", f"--ytdl-raw-options-append=sub-langs={CAPTIONS},-live_chat",
                 # A stream address is given for one IP: with several IPv6 addresses (Windows' temporary ones) the player
                 # sometimes asked from another and got 403 (1 in 4 on this PC); over IPv4 there is one (10 of 10 played).
                 "--ytdl-raw-options-append=force-ipv4=",
                 *BUFFER_ARGS,
                 f"--script-opts-append=watchtracker-identity={launch.encode_identity(ident)}"]
        if signed_in:
            extra.append(f"--ytdl-raw-options-append=cookies={self._jar('play')}")
        info = self._prepared(video)
        if info is not None:
            extra.append(f"--script-opts-append=wt-info={info}")
        skips = self._skips_soon(video)
        if skips:                          # wt-player skips them: "start/end/label;..."
            extra.append("--script-opts-append=wt-skips=" + ";".join(f"{k['start']:g}/{k['end']:g}/{k['label']}" for k in skips))
        if ident.get("title"):
            extra.append(f"--force-media-title={label}")
        return extra

    def start_sign_in(self) -> dict:
        """Opens the sign-in window (yt_signin); settings() says when it is over and how it went."""
        screen = getattr(self.player_host, "sign_in", None) if self.in_process else None
        edge = None if self.in_process else launcher.find_edge()
        if screen is None and edge is None:
            raise ValueError("Signing in needs Microsoft Edge on this computer.")
        with self._lock:
            if self._signing_in:
                return self.settings()
            self._signing_in, self._sign_in_error = True, None

        def run():
            try:
                if screen is not None:
                    self.set_cookies(self._sign_in_on_phone(screen) or "none")
                else:
                    self.set_cookies(yt_signin.sign_in(edge, self.paths.data / "web" / "youtube-signin") or "none")
            except ValueError:
                self._sign_in_error = "Sign-in was not finished."
            except Exception:  # noqa: BLE001 - said on the page, logged here
                log.exception("youtube sign-in")
                self._sign_in_error = "Could not finish signing in. Please try again."
            finally:
                self._signing_in = False
        threading.Thread(target=run, name="youtube-signin", daemon=True).start()
        return self.settings()

    def _sign_in_on_phone(self, screen) -> str:
        """The app's sign-in screen writes what it got (nothing, when closed unsigned) into a private file."""
        out = self.cookie_file.with_name("youtube-cookies.new.txt")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        screen(str(out))
        deadline = time.time() + yt_signin.SIGN_IN_WAIT_S
        while not out.is_file():
            if time.time() > deadline:
                raise ValueError("the sign-in screen did not answer")
            time.sleep(0.5)
        text = out.read_text(encoding="utf-8")
        out.unlink(missing_ok=True)
        return text

    def _remember_restricted(self, video: str) -> None:
        """So that the next start of it is signed in at once, without a failed try first."""
        self._restricted.add(video)
        with self._txn():
            store = self._load()
            store["age_restricted"] = [*[v for v in store.get("age_restricted") or [] if v != video], video][-200:]
            self._save(store)

    # ------------------------------------------------------------------ starting sooner
    def prefetch(self, video: str) -> dict:
        """The pointer rests on a video: ask yt-dlp now, so that a click opens the player straight on the streams.
        One at a time (YouTube dislikes a crowd of requests); nothing on the phone or for age-restricted videos."""
        if self.in_process:
            return self._prefetch_here(video)
        cmd = ytdlp.command(self.paths)
        restricted = video in self._restricted
        with self._lock:
            if (cmd is None or (restricted and not self.signed_in()) or self._preparing
                    or self._prepared_file(video) is not None):
                return {"started": False}
            done = self._preparing[video] = threading.Event()

        def run():
            try:
                self.skips(video)
                flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
                sign = []
                if restricted:
                    rt = ytdlp.js_runtime(self.paths)
                    sign = ["--cookies", str(self._jar("ahead")), *(["--js-runtimes", rt] if rt else [])]
                r = subprocess.run(
                    [*cmd, "-J", "--no-warnings", "--ignore-config", "--force-ipv4", "--no-playlist", "--no-js-runtimes", *sign,
                     "--cache-dir", str(self.paths.cache / "yt-dlp"), "-f", format_for(self._quality()),
                     "--write-subs", "--write-auto-subs", "--sub-langs", f"{CAPTIONS},-live_chat",
                     "--sub-format", "ass/srt/vtt/best", f"https://www.youtube.com/watch?v={video}"],
                    capture_output=True, timeout=LIST_TIMEOUT_S, **flags)
                if r.returncode == 0:
                    self.info_dir.mkdir(parents=True, exist_ok=True)
                    tmp = self.info_dir / f"{video}.tmp"
                    tmp.write_bytes(r.stdout)
                    tmp.replace(self._info_file(video))
                    for old in sorted(self.info_dir.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-INFO_KEEP]:
                        old.unlink(missing_ok=True)
            except (OSError, subprocess.TimeoutExpired) as e:
                log.info("youtube prefetch %s: %s", video, e)      # a click asks again, the ordinary way
            finally:
                with self._lock:
                    self._preparing.pop(video, None)
                done.set()
        threading.Thread(target=run, name="youtube-prefetch", daemon=True).start()
        return {"started": True}

    def _phone_argv(self, video: str, signed_in: bool = False) -> list[str]:
        sign = []
        if signed_in:                        # signed in, YouTube's puzzles must be solved: the app's QuickJS
            rt = ytdlp.js_runtime(self.paths)
            sign = ["--cookies", str(self._jar("phone")), *(["--js-runtimes", rt] if rt else [])]
        # yt-dlp's cache (YouTube's player code, solved puzzles): without it every signed-in start solves them again.
        return ["--no-js-runtimes", *sign, "--cache-dir", str(self.paths.cache / "yt-dlp"), "--force-ipv4", "--ignore-config", "--no-playlist",
                f"https://www.youtube.com/watch?v={video}"]

    def _phone_extract(self, video: str) -> dict:
        """The video's formats; one refused for its age is asked for again with the sign-in, when there is one."""
        self.take_handoff()
        signed_in = video in self._restricted and self.signed_in()
        if not signed_in:
            try:
                return self._extract(self._phone_argv(video), "play")
            except Unavailable as e:
                if not _AGE.search(str(e)) or not self.signed_in():
                    raise
            self._remember_restricted(video)
        try:
            return self._extract(self._phone_argv(video, True), "play")
        except Unavailable as e:
            if _AGE.search(str(e)):
                self._end_sign_in()            # YouTube ended it, as on the computer: the next start asks for a new one
            raise

    def make_ready(self, video: str) -> None:
        """prefetch, and wait for it: for preparing several videos one after another."""
        self.prefetch(video)
        with self._lock:
            busy = self._preparing.get(video)
        if busy is not None:
            busy.wait(LIST_TIMEOUT_S)

    def _prefetch_here(self, video: str) -> dict:
        """The phone: the same head start, with yt-dlp inside the app."""
        with self._lock:
            if self._preparing or self._held(video) is not None:
                return {"started": False}
            done = self._preparing[video] = threading.Event()

        def run():
            try:
                self.skips(video)
                kept = list(self._infos.items())[-(INFO_HELD - 1):]
                self._infos = {**dict(kept), video: (time.time(), self._phone_extract(video))}
            except Unavailable as e:
                log.info("youtube prefetch %s: %s", video, e)
            finally:
                with self._lock:
                    self._preparing.pop(video, None)
                done.set()
        threading.Thread(target=run, name="youtube-prefetch", daemon=True).start()
        return {"started": True}

    def _held(self, video: str) -> dict | None:
        at, info = self._infos.get(video, (0.0, None))
        return info if time.time() - at < INFO_TTL_S else None

    def _info_for_phone(self, video: str) -> dict:
        with self._lock:
            busy = self._preparing.get(video)
        if busy is not None:
            busy.wait(LIST_TIMEOUT_S)
        info = self._held(video)
        self._infos.pop(video, None)          # used once: a second try asks afresh
        return info if info is not None else self._phone_extract(video)

    def _captions_here(self, video: str, subs: list[dict]) -> list[dict]:
        """The caption files, each fetched once and kept: YouTube soon refuses these addresses (its translations above
        all, "too many requests"), and a player given them asks again at every open. One it refuses is left out, so
        the next language is the one shown."""
        folder = self.paths.cache / "captions"

        def fetch(s: dict) -> dict | None:
            f = folder / f"{video}.{s['lang']}.vtt"
            if not f.is_file():
                try:
                    data = _download(s["url"])
                    folder.mkdir(parents=True, exist_ok=True)
                    tmp = f.with_suffix(".tmp")
                    tmp.write_bytes(data)
                    tmp.replace(f)
                except OSError as e:
                    log.info("youtube captions %s %s: %s", video, s["lang"], e)
                    return None
            return {**{k: v for k, v in s.items() if k != "url"}, "path": str(f)}

        with ThreadPoolExecutor(max_workers=max(1, len(subs))) as pool:
            got = [s for s in pool.map(fetch, subs) if s is not None]
        for i, s in enumerate(got):
            s["default"] = i == 0
        with contextlib.suppress(OSError):
            for old in sorted(folder.glob("*.vtt"), key=lambda p: p.stat().st_mtime)[:-CAPTIONS_KEEP]:
                old.unlink(missing_ok=True)
        return got

    def _info_file(self, video: str) -> Path:
        # An answer names its streams: one made for another quality must not be used.
        return self.info_dir / f"{video}.{self._quality()}.json"

    def _prepared_file(self, video: str):
        f = self._info_file(video)
        try:
            return f if time.time() - f.stat().st_mtime < INFO_TTL_S else None
        except OSError:
            return None

    def _prepared(self, video: str):
        """The answer prepared for this video; one still being fetched is waited for (quicker than asking twice)."""
        with self._lock:
            busy = self._preparing.get(video)
        if busy is not None:
            busy.wait(LIST_TIMEOUT_S)
        return self._prepared_file(video)

    def _skips_soon(self, video: str) -> list[dict]:
        got: list[dict] = []
        t = threading.Thread(target=lambda: got.extend(self.skips(video)), name="youtube-skips", daemon=True)
        t.start()
        t.join(SKIPS_WAIT_S)
        return list(got)

    def age_restricted(self, video: str, *, signed_in: bool = False) -> bool:
        """Whether YouTube refuses this video for its age limit (asked after a player could not open it)."""
        cmd = ytdlp.command(self.paths)
        if cmd is None:
            return False
        extra = []
        if signed_in:
            rt = ytdlp.js_runtime(self.paths)
            extra = ["--cookies", str(self._jar("ask")), *(["--js-runtimes", rt] if rt else [])]
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        try:
            r = subprocess.run([*cmd, "--simulate", "--ignore-config", "--force-ipv4", "--no-playlist", *extra,
                                f"https://www.youtube.com/watch?v={video}"], capture_output=True, timeout=LIST_TIMEOUT_S, **flags)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.info("youtube %s: could not ask why it failed: %s", video, e)
            return False
        errors = [x for x in r.stderr.decode("utf-8", "replace").splitlines() if x.startswith("ERROR")]
        return r.returncode != 0 and any(_AGE.search(x) for x in errors)

    # ------------------------------------------------------------------ the sign-in for age-restricted videos
    def signed_in(self) -> bool:
        """A saved sign-in that still is one: YouTube takes LOGIN_INFO away from a session it has ended."""
        try:
            text = self.cookie_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return False
        return any(line.split("\t")[5:6] == ["LOGIN_INFO"] for line in text.splitlines())

    def _jar(self, use: str) -> Path:
        """A copy of the sign-in for one kind of use. yt-dlp writes what YouTube answers back into the file it is
        given, so one bad answer would otherwise sign the saved file out for good: the copy is taken over by the
        saved file at the next use, but only while it still is a sign-in (YouTube renews its cookies as they are
        used; a sign-in that is never given the renewed ones ends within hours)."""
        jar = self.cookie_file.with_name(f"youtube-cookies.{use}.txt")
        with _JAR_LOCK:
            self._adopt_renewed()
            try:
                shutil.copyfile(self.cookie_file, jar)
            except OSError as e:
                log.warning("youtube: could not copy the sign-in: %s", e)
        return jar

    @property
    def _ended_file(self) -> Path:
        return self.cookie_file.with_name("youtube-cookies.txt.ended")

    def _end_sign_in(self) -> None:
        """A sign-in YouTube no longer accepts is put aside, so that nothing signed in is tried with it again."""
        with _JAR_LOCK:
            with contextlib.suppress(OSError):
                self.cookie_file.replace(self._ended_file)
            for f in self.cookie_file.parent.glob("youtube-cookies.*.txt"):
                f.unlink(missing_ok=True)

    def _sign_in_message(self, never_signed_in: str) -> str:
        return AGE_SIGN_IN_FAILED if self.cookie_file.is_file() or self._ended_file.is_file() else never_signed_in

    def _adopt_renewed(self) -> None:
        """The newest copy that yt-dlp wrote after the saved file was, if it still holds a sign-in, becomes the saved file."""
        try:
            saved = self.cookie_file.stat().st_mtime
            newer = [(c.stat().st_mtime, c) for c in self.cookie_file.parent.glob("youtube-cookies.*.txt")
                     if c.stat().st_mtime > saved and c.name != "youtube-cookies.new.txt"]
        except OSError:
            return
        for _, copy in sorted(newer, reverse=True):
            try:
                self.set_cookies(copy.read_text(encoding="utf-8"))
                return
            except (OSError, UnicodeError, ValueError):
                continue                      # signed out in that run: the saved file is kept as it is

    def set_cookies(self, text: str) -> dict:
        """A cookies.txt (Netscape format) exported from a signed-in browser; "" forgets it. Only YouTube's own lines
        are kept."""
        if not text.strip():
            for f in (self.cookie_file, self._ended_file, *self.cookie_file.parent.glob("youtube-cookies.*.txt")):
                f.unlink(missing_ok=True)
            return self._settings_now()
        lines, names = [], set()
        for line in text.splitlines():
            cells = line.split("\t")
            domain = cells[0].removeprefix("#HttpOnly_").lstrip(".")
            if len(cells) == 7 and (domain == "youtube.com" or domain.endswith(".youtube.com")):
                lines.append(line)
                names.add(cells[5])
        if "LOGIN_INFO" not in names or not names & _LOGIN_COOKIES:
            raise ValueError("That file has no YouTube sign-in in it. Export it while signed in to YouTube.")
        self.cookie_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cookie_file.with_suffix(".tmp")
        tmp.write_text("# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        tmp.replace(self.cookie_file)
        self._ended_file.unlink(missing_ok=True)
        return self._settings_now()

    # ------------------------------------------------------------------ the phone's player screen
    async def _start_native(self, video: str, list_id: str | None, eps: list[dict], ep: dict | None, start: float,
                            ident: dict, label: str):
        """yt-dlp (no JS engine: the visionOS client answers without one) gives YouTube's HLS playlist: every quality in
        one address, so the screen's own automatic quality and Quality / Audio menus work as for other sources."""
        job = self.jobs.register(kind="youtube", target={"youtube": {"video": video, "list": list_id}}, label=label,
                                 start=start, state="resolving")
        nxt = eps[eps.index(ep) + 1] if ep is not None and eps.index(ep) + 1 < len(eps) else None
        tries = {"n": 0}
        loop = asyncio.get_running_loop()        # failed() below is called on the job watcher's thread
        skips = await asyncio.to_thread(self.skips, video)

        async def open_it(at: float) -> bool:
            tries["n"] += 1
            try:
                info = await asyncio.to_thread(self._info_for_phone, video)
                req = native_request(info, label, at, f"youtube:{list_id or video}", nxt is not None, skips)
                req["subtitles"] = await asyncio.to_thread(self._captions_here, video, req["subtitles"])
            except (Unavailable, LookupError) as e:
                log.info("job %s: YouTube video %s: %s", job.id, video, e)
                if _AGE.search(str(e)):
                    self._refuse(job, self._sign_in_message(AGE_ON_PHONE))
                    return False
                job.state, job.message = "failed", "This video could not be opened. Please try again in a moment."
                if self.web_host is not None:
                    job.embed = {"fallback": True}
                return False
            except Exception:  # noqa: BLE001 - whatever went wrong, the page must not wait on "Opening" for good
                log.exception("job %s: YouTube video %s", job.id, video)
                job.state, job.message = "failed", "This video could not be opened. Please try again in a moment."
                return False
            handle = self.player_host.open(req, {"identity": ident})
            handle.discard_events()
            self.jobs.attach_handle(job, handle)
            version = ytdlp.program(self.paths)[1]
            job._on_playing = lambda: ytdlp.report_success(self.paths, version)

            def failed(code):
                # A refused address (403) now and then: one more try with a fresh one, at the same moment.
                if tries["n"] < 2 and not job._stopping:
                    asyncio.run_coroutine_threadsafe(open_it(handle.position_s or at), loop)
                    return
                what = ytdlp.report_failure(self.paths, version, "play")
                log.info("job %s: YouTube video %s did not open (%s); updater: %s", job.id, video, code, what)
                job.state, job.message = "failed", "This video could not be opened. Please try again in a moment."
                if self.web_host is not None:
                    job.embed = {"fallback": True}
            job._on_open_failed = failed
            if nxt is not None:
                self._spawn(self._next_native(job, handle, list_id, nxt))
            return True

        await open_it(start)
        return job

    async def _start_embed(self, video: str, list_id: str | None, eps: list[dict], ep: dict | None, start: float,
                           ident: dict, label: str):
        """YouTube's own player in the page, as a screen like the phone's (tvplayer.WebPlayerHost): the page reports
        what it plays, so it is tracked like any other play. Used when yt-dlp cannot open a video."""
        job = self.jobs.register(kind="youtube", target={"youtube": {"video": video, "list": list_id}}, label=label,
                                 start=start, state="launching")
        nxt = eps[eps.index(ep) + 1] if ep is not None and eps.index(ep) + 1 < len(eps) else None
        skips = await asyncio.to_thread(self.skips, video)
        handle = self.web_host.open({"url": f"https://www.youtube.com/watch?v={video}", "title": label, "start_s": float(start)},
                                    {"identity": ident})
        handle.discard_events()
        self.jobs.attach_handle(job, handle)
        job.embed = {"item_id": handle.item_id, "video": video, "list": list_id, "start": float(start), "title": label,
                     "next": {"video": nxt["id"], "label": f"E{nxt['episode']:g} · {nxt['name']}"} if nxt else None,
                     "skips": skips}
        self._spawn(self._watch_embed(handle))
        return job

    def video_title(self, video: str) -> str:
        """The name of a video: from a listing already fetched (search, subscriptions, a playlist), else YouTube's
        oEmbed (public, no key). The one place a play's title comes from, so the player, the history and the Home
        cards all carry the same name whichever page the video was opened from."""
        with self._lock:
            values = [v for _, v in self._cache.values()]
        for v in values:
            entries = v.get("entries") if isinstance(v, dict) else v if isinstance(v, list) else []
            for e in entries or []:
                if isinstance(e, dict) and e.get("id") == video and e.get("title"):
                    return str(e["title"])[:300]
        return self._oembed_title(video)

    def repair_titles(self, rw) -> int:
        """Videos recorded before titles came from one place were saved as "YouTube": give them their names."""
        from watchtracker.identity import add_alias, normalize_title
        with self.ro() as c:
            rows = c.execute("SELECT id, identity_key FROM media WHERE identity_key LIKE 'youtube:%' AND identity_key NOT LIKE"
                             " 'youtube:list:%' AND title IN ('YouTube', '', 'Untitled') LIMIT 100").fetchall()
        fixed = 0
        for r in rows:
            title = self.video_title(r["identity_key"].split(":", 1)[1])
            if not title:
                continue
            with rw() as c:
                c.execute("UPDATE media SET title=?, title_norm=? WHERE id=?", (title, normalize_title(title), r["id"]))
                add_alias(c, r["id"], title, "media-title")
                c.commit()
            fixed += 1
        return fixed

    def _oembed_title(self, video: str) -> str:
        try:
            d = json.loads(self._get("https://www.youtube.com/oembed?" + urllib.parse.urlencode(
                {"url": f"https://www.youtube.com/watch?v={video}", "format": "json"})))
            return str(d.get("title") or "")[:300]
        except Exception as e:  # noqa: BLE001 - without it the play is still tracked, under the video's id
            log.info("oembed %s: %s", video, e)
            return ""

    async def _watch_embed(self, handle) -> None:
        """A page that went away with the frame in it ends the play (nobody else may be asking)."""
        while handle.alive:
            await asyncio.sleep(5)
            self.web_host.reap()

    # ------------------------------------------------------------------ SponsorBlock
    def settings(self) -> dict:
        self.take_handoff()
        return self._settings_now()

    def _settings_now(self) -> dict:
        return {"skip_sponsors": self._load().get("skip_sponsors", True), "signed_in": self.signed_in(),
                "can_sign_in": os.environ.get("WATCHWEB_PLATFORM") != "android-tv",   # the family TV holds nobody's account
                "signing_in": self._signing_in, "sign_in_error": self._sign_in_error}

    def set_settings(self, skip_sponsors: bool) -> dict:
        with self._txn():
            store = self._load()
            store["skip_sponsors"] = bool(skip_sponsors)
            self._save(store)
        return self.settings()

    def skips(self, video: str) -> list[dict]:
        """Sponsor messages, self-promotion and "subscribe" reminders in a video, from SponsorBlock (community-made,
        no key): [{"start", "end", "label"}]. Asked by the first 4 characters of the id's SHA-256, so SponsorBlock
        does not learn which video is watched. Nothing (not an error) when it is off or does not answer."""
        if not self.settings()["skip_sponsors"]:
            return []
        def fetch():
            try:
                prefix = hashlib.sha256(video.encode()).hexdigest()[:4]
                q = urllib.parse.urlencode({"categories": json.dumps(list(SKIP_LABELS)), "actionType": "skip"})
                rows = json.loads(self._get(f"https://sponsor.ajay.app/api/skipSegments/{prefix}?{q}"))
            except urllib.error.HTTPError as e:
                if e.code == 404:              # none for any video with this prefix
                    return []
                raise
            return parse_skips(rows, video)
        try:
            return self._cached(f"sb:{video}", SKIPS_TTL_S, fetch)
        except Exception as e:  # noqa: BLE001 - skipping is a nicety; the video plays without it
            log.info("sponsorblock %s: %s", video, e)
            return []

    async def _next_native(self, job, handle, list_id: str, nxt: dict) -> None:
        """The screen's "Up next" card, and the next episode when this one ends."""
        handle.offer_next(f"E{nxt['episode']:g} · {nxt['name']}")
        while not handle.ended and not await handle.wait_closed(1):
            pass
        if handle.ended and not job._stopping:
            log.info("job %s: episode ended; playing the next one", job.id)
            await self.play(nxt["id"], list_id)

    def _quality(self) -> int:
        """The height to open at: the player's last choice, lowered while the connection was lately too slow for it."""
        try:
            saved = json.loads((self.paths.data / "mpv" / "wt-player.json").read_text(encoding="utf-8"))
            q, auto = saved.get("yt_quality"), saved.get("yt_auto")
        except (OSError, ValueError, AttributeError):
            return DEFAULT_QUALITY
        q = int(q) if isinstance(q, (int, float)) and 144 <= q <= 4320 else DEFAULT_QUALITY
        if isinstance(auto, dict) and time.time() - (auto.get("t") or 0) < AUTO_HOLD_S and isinstance(auto.get("h"), int):
            q = min(q, max(auto["h"], 144))
        return q

    async def _episodes(self, job, show: str, list_id: str, eps: list[dict], ep: dict) -> None:
        """The player's Next / Previous / Episodes menu and Up next, and playing on at the end of an episode."""
        pid = job.pid
        if pid is None:
            return
        cur = eps.index(ep)
        nav = {"nav": "goto", "title": show, "season": ep["season"], "episode": ep["episode"],
               "subtitle": f"Season {ep['season']} · Episode {ep['episode']:g}", "current": cur + 1,
               "items": [{"label": f"{e['episode']:g}. {e['name']}" if e["season"] == ep["season"]
                          else f"S{e['season']} E{e['episode']:g}. {e['name']}"} for e in eps]}
        pipe = player_ctl.pipe_name(pid)
        sent = False
        while job.pid == pid and job.state in ("launching", "playing"):
            try:
                if not sent:
                    await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "user-data/wt/nav", nav], 2.0)
                    sent = True
                else:
                    value = await asyncio.to_thread(player_ctl.request, pipe, ["get_property", "user-data/wt/goto"], 2.0)
                    if value not in (None, ""):
                        goto = int(float(value))
                        if 1 <= goto <= len(eps) and goto - 1 != cur:
                            try:
                                await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "pause", True], 2.0)
                            except player_ctl.PlayerUnreachable:
                                pass
                            await self.play(eps[goto - 1]["id"], list_id)
                            return
                        await asyncio.to_thread(player_ctl.request, pipe, ["set_property", "user-data/wt/goto", ""], 2.0)
            except (player_ctl.PlayerUnreachable, ValueError):
                pass
            await asyncio.sleep(1.0)
        if self.session_eof is None or job.session_id is None or job._stopping or cur + 1 >= len(eps):
            return
        reached = None
        for _ in range(20):                # the tracker writes the session's end a moment after mpv quits
            # The last session of this player: a quality / audio change in the player opens the video again (a new one).
            sid = await asyncio.to_thread(self.jobs.find_session, pid, int(job.created_at * 1000) - 2000) or job.session_id
            reached = await asyncio.to_thread(self.session_eof, sid)
            if reached is not None:
                break
            await asyncio.sleep(0.5)
        if reached:
            log.info("job %s: episode ended; playing the next one", job.id)
            await self.play(eps[cur + 1]["id"], list_id)


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=CAPTION_TIMEOUT_S) as r:      # noqa: S310 - YouTube's own https address
        return r.read()


def native_request(info: dict, title: str, start: float, show: str, may_continue: bool, skips: list | None = None) -> dict:
    """What the phone's player screen opens: YouTube's HLS playlist (every quality), with the headers yt-dlp asked
    with, and YouTube's captions in the CAPTIONS languages (its own before automatic ones). LookupError: no playlist."""
    fmts = info.get("formats") or []
    hls = [f for f in fmts if f.get("protocol") == "m3u8_native" and f.get("manifest_url")]
    audio = None
    if hls:
        url, headers, mime = hls[0]["manifest_url"], hls[0].get("http_headers") or {}, "application/x-mpegURL"
    elif (pair := _separate(fmts)):         # signed in there is no playlist, and one file means 360p at most
        url, audio, headers, mime = pair[0]["url"], pair[1]["url"], pair[0].get("http_headers") or {}, None
    else:                                   # no playlist: the best file with sound and picture together
        both = [f for f in fmts if f.get("protocol") == "https" and f.get("vcodec") not in (None, "none")
                and f.get("acodec") not in (None, "none")]
        if not both:
            raise LookupError("no playable format")
        best = max(both, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))
        url, headers, mime = best["url"], best.get("http_headers") or {}, None
    subs = []
    for lang in CAPTIONS.split(","):
        for kind, auto in (("subtitles", False), ("automatic_captions", True)):
            vtt = [t for t in (info.get(kind) or {}).get(lang) or [] if t.get("ext") == "vtt" and t.get("url")]
            if vtt:
                subs.append({"url": vtt[0]["url"], "lang": lang, "format": "vtt", "default": not subs,
                             "label": vtt[0].get("name") or lang})
                break
    return {"url": url, "headers": {str(k): str(v) for k, v in headers.items()}, "title": title, "start_s": float(start),
            "subtitles": subs, "audio_lang": None, "show": show, "mime": mime, "may_continue": may_continue,
            "skips": list(skips or []), **({"audio_url": audio} if audio else {})}


def _separate(fmts: list) -> tuple[dict, dict] | None:
    """(picture, sound) as two files the phone joins: up to 1080p, H.264 before VP9 (its decoder is everywhere)."""
    direct = [f for f in fmts if f.get("protocol") == "https" and f.get("url")]
    pictures = [f for f in direct if f.get("vcodec") not in (None, "none") and f.get("acodec") == "none"
                and not str(f.get("vcodec")).startswith("av01") and 0 < (f.get("height") or 0) <= 1080]
    sounds = [f for f in direct if f.get("acodec") not in (None, "none") and f.get("vcodec") == "none"]
    if not pictures or not sounds:
        return None
    return (max(pictures, key=lambda f: (f.get("height") or 0, str(f.get("vcodec")).startswith("avc1"), f.get("tbr") or 0)),
            max(sounds, key=lambda f: (f.get("language_preference") or 0, f.get("ext") == "m4a", f.get("abr") or f.get("tbr") or 0)))


def parse_skips(rows, video: str) -> list[dict]:
    """SponsorBlock's answer for a hash prefix -> this video's segments to skip, in order, overlaps merged."""
    segs = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or r.get("videoID") != video:
            continue
        for g in r.get("segments") or []:
            seg = g.get("segment") if isinstance(g, dict) else None
            if (isinstance(seg, list) and len(seg) == 2 and all(isinstance(x, (int, float)) for x in seg)
                    and g.get("category") in SKIP_LABELS and seg[1] - seg[0] >= 1):
                segs.append([float(seg[0]), float(seg[1]), SKIP_LABELS[g["category"]]])
    segs.sort()
    out: list[dict] = []
    for a, b, label in segs:
        if out and a <= out[-1]["end"] + 0.5:
            out[-1]["end"] = max(out[-1]["end"], b)
        else:
            out.append({"start": round(a, 2), "end": round(b, 2), "label": label})
    return out


def avatar_of(d: dict) -> str | None:
    """The channel's profile picture from its page's pictures: the square one (the others are the banner), resized."""
    ts = [t for t in d.get("thumbnails") or [] if isinstance(t, dict) and isinstance(t.get("url"), str)]
    sq = [t for t in ts if t.get("width") and t.get("width") == t.get("height")]
    url = max(sq, key=lambda t: t["width"])["url"] if sq else next((t["url"] for t in ts if t.get("id") == "avatar_uncropped"), None)
    return re.sub(r"=s\d+", "=s240", url, count=1) if url else None


def _when(iso: str) -> float:
    try:
        import datetime
        return datetime.datetime.fromisoformat(iso).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _known(old, ids: list[str]) -> list[str]:
    seen = list(dict.fromkeys([*(old or []), *ids]))
    return seen[-(MAX_EPISODES * 2):]


def _http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/atom+xml,*/*"})
    with urllib.request.urlopen(req, timeout=15) as r:        # noqa: S310 - fixed https host
        return r.read(2_000_000)


def valid_video(v) -> str:
    if not isinstance(v, str) or not VIDEO_ID.match(v):
        raise ValueError("video must be a YouTube video id")
    return v


def valid_list(v) -> str:
    if not isinstance(v, str) or not LIST_ID.match(v):
        raise ValueError("list must be a YouTube playlist id")
    return v

