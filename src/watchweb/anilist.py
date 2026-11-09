"""AniList straight from the website: catalog, search, schedule, details, covers.

anime-sh's metadata client does the same GraphQL calls, but it needs anime-sh
installed (and its whole container started) before a poster can be shown, and
it fetches one show at a time. This client has no dependencies, shares one
in-memory cache with stale-on-error, backs off while AniList says no (429, or
the 403 "temporarily disabled" it has answered with for days), and batches
cover lookups: cards that appear within ~40 ms become one request.

The field list is anime-sh's (`_MEDIA_FIELDS`), so cover URLs are identical and
the files cached under cache\\web\\img keep matching. The transport is a plain
sync callable(payload) -> parsed body, run in a thread; tests pass a fake.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
import urllib.error
import urllib.request

log = logging.getLogger("watchweb.anilist")

API = "https://graphql.anilist.co"
TIMEOUT_S = 12
BLOCK_S = 60.0                    # how long 403 / 5xx / a 429 without Retry-After keeps us quiet
STALE_MAX_S = 7 * 86400           # as anime-sh: past a week "stale" and "wrong" are the same thing
CACHE_MAX = 500
COVER_TTL_S = 24 * 3600
COVER_WINDOW_S = 0.04
COVER_CHUNK = 50

TTL_SEARCH, TTL_MEDIA, TTL_TRENDING, TTL_SEASONAL, TTL_SCHEDULE = 15 * 60, 3600, 3600, 6 * 3600, 30 * 60

MEDIA_FIELDS = """
id idMal
title { romaji english native }
synonyms
format status episodes season seasonYear genres
description(asHtml: false)
coverImage { large }
bannerImage
duration
averageScore popularity
studios(isMain: true) { nodes { name isAnimationStudio } }
nextAiringEpisode { episode airingAt }
"""

Q_TRENDING = f"""
query Trending($perPage: Int) {{
  Page(perPage: $perPage) {{ media(type: ANIME, sort: TRENDING_DESC) {{ {MEDIA_FIELDS} }} }}
}}"""
Q_SEASONAL = f"""
query Seasonal($season: MediaSeason, $year: Int, $perPage: Int) {{
  Page(perPage: $perPage) {{
    media(type: ANIME, season: $season, seasonYear: $year, sort: POPULARITY_DESC) {{ {MEDIA_FIELDS} }}
  }}
}}"""
Q_AIRING = f"""
query Airing($start: Int, $end: Int, $perPage: Int) {{
  Page(perPage: $perPage) {{
    airingSchedules(airingAt_greater: $start, airingAt_lesser: $end, sort: TIME) {{
      episode airingAt
      media {{ {MEDIA_FIELDS} }}
    }}
  }}
}}"""
Q_SEARCH = f"""
query Search($search: String, $perPage: Int) {{
  Page(perPage: $perPage) {{ media(search: $search, type: ANIME, sort: SEARCH_MATCH) {{ {MEDIA_FIELDS} }} }}
}}"""
Q_MEDIA = f"""
query Media($id: Int) {{
  Media(id: $id, type: ANIME) {{
    {MEDIA_FIELDS}
    relations {{ edges {{ relationType node {{ type {MEDIA_FIELDS} }} }} }}
  }}
}}"""
Q_COVERS = """
query Covers($ids: [Int], $perPage: Int) {
  Page(perPage: $perPage) { media(id_in: $ids, type: ANIME) { id coverImage { large } bannerImage } }
}"""


class AniListError(Exception):
    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.retry_after = status, retry_after


def _error_message(body) -> str | None:
    """First errors[].message of a GraphQL body (bytes, str or dict), if any."""
    try:
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8", "replace")
        if isinstance(body, str):
            body = json.loads(body)
        msg = body["errors"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    return msg.strip() if isinstance(msg, str) and msg.strip() else None


def urllib_transport(payload: dict) -> dict:
    req = urllib.request.Request(API, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "watch-tracker-web"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        reason = _error_message(raw)
        if e.code == 429:
            try:
                wait = float(e.headers.get("Retry-After")) if e.headers else None
            except (TypeError, ValueError):
                wait = None
            raise AniListError("AniList is rate-limiting requests" + (f": {reason}" if reason else ""),
                               429, wait) from None
        raise AniListError(f"AniList: {reason}" if reason else f"AniList request failed (HTTP {e.code})",
                           e.code) from None
    except (urllib.error.URLError, OSError, ValueError) as e:      # timeouts, DNS, refused, bad JSON
        raise AniListError(f"AniList is unreachable: {getattr(e, 'reason', None) or e}") from None
    if not isinstance(body, dict):
        raise AniListError("AniList returned something unexpected")
    if body.get("errors") and not body.get("data"):
        raise AniListError(f"AniList: {_error_message(body) or 'error'}")
    return body


# ---------------------------------------------------------------------------- pure helpers

def preferred_title(m: dict) -> str:
    t = m.get("title") or {}
    return t.get("english") or t.get("romaji") or t.get("native") or "Unknown"


def clean_synopsis(text: str | None) -> str | None:
    if not text:
        return None
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def main_studio(studios) -> str | None:
    nodes = (studios or {}).get("nodes") or []
    animation = [n for n in nodes if n.get("isAnimationStudio")]     # a real animation studio first
    pick = animation or nodes
    return pick[0].get("name") if pick else None


def aired_through(m: dict, now_ms: int | None = None) -> int | None:
    """Highest episode that has aired, or None without a schedule (anime-sh's Anime.aired_through):
    nextAiringEpisode is the first one not out yet, unless its air time has already passed."""
    nxt = m.get("nextAiringEpisode") or {}
    ep = nxt.get("episode")
    if ep is None:
        return None
    at = nxt.get("airingAt")
    now = time.time() * 1000 if now_ms is None else now_ms
    if at and at * 1000 <= now:
        return ep
    return max(ep - 1, 0)


# ---------------------------------------------------------------------------- client

class AniList:
    def __init__(self, transport=None, *, max_concurrent: int = 3):
        self._transport = transport or urllib_transport
        self._max = max_concurrent
        self._sem: tuple | None = None                         # (loop, Semaphore): a semaphore belongs to one loop
        self._cache: dict[str, tuple[float, float, dict]] = {}  # key -> (expires_at, stored_at, data)
        self._inflight: dict[str, asyncio.Future] = {}
        self._blocked_until = 0.0
        self._blocked_status: int | None = None
        self._blocked_msg = ""
        self._covers: dict[int, tuple[float, dict]] = {}        # id -> (expires_at, {"poster", "banner"})
        self._cover_wait: dict[int, asyncio.Future] = {}
        self._cover_task: asyncio.Task | None = None

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem[0] is not loop:
            self._sem = (loop, asyncio.Semaphore(self._max))
        return self._sem[1]

    # ------------------------------------------------------------ core
    def _remember(self, key: str, ttl_s: float, data: dict):
        now = time.time()
        self._cache.pop(key, None)
        self._cache[key] = (now + ttl_s, now, data)
        while len(self._cache) > CACHE_MAX:
            self._cache.pop(next(iter(self._cache)))            # oldest stored first

    def _stale_or_raise(self, key: str, err: AniListError):
        hit = self._cache.get(key)
        if hit is not None and time.time() - hit[1] <= STALE_MAX_S:
            log.info("AniList unavailable (%s); serving the stored answer for %s", err, key)
            return hit[2]
        raise err

    def _block(self, e: AniListError):
        if e.status == 429:
            wait = e.retry_after if e.retry_after and e.retry_after > 0 else BLOCK_S
        elif e.status == 403 or (e.status is not None and e.status >= 500):
            wait = BLOCK_S
        else:
            return
        self._blocked_until = time.time() + wait
        self._blocked_status, self._blocked_msg = e.status, str(e)

    async def _query(self, key: str, ttl_s: float, op: str, query: str, variables: dict) -> dict:
        hit = self._cache.get(key)
        if hit is not None and hit[0] > time.time():
            return hit[2]
        fut = self._inflight.get(key)
        if fut is not None:                                     # the same question is already out
            return await asyncio.shield(fut)
        fut = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            data = await self._fetch(key, ttl_s, op, query, variables)
        except Exception as e:
            fut.set_exception(e)
            fut.exception()                                     # retrieved: no "never retrieved" noise without waiters
            raise
        except BaseException:
            fut.cancel()
            raise
        else:
            fut.set_result(data)
            return data
        finally:
            self._inflight.pop(key, None)

    async def _fetch(self, key: str, ttl_s: float, op: str, query: str, variables: dict) -> dict:
        left = self._blocked_until - time.time()
        if left > 0:
            note = f"{self._blocked_msg} (try again in about {int(left) + 1} s)"
            return self._stale_or_raise(key, AniListError(note, self._blocked_status, left))
        payload = {"operationName": op, "query": query, "variables": variables}
        try:
            async with self._semaphore():
                body = await asyncio.to_thread(self._transport, payload)
            if not isinstance(body, dict) or body.get("data") is None:
                reason = _error_message(body) if isinstance(body, dict) else None
                raise AniListError(f"AniList: {reason}" if reason else "AniList returned no data")
        except AniListError as e:
            self._block(e)
            return self._stale_or_raise(key, e)
        data = body["data"]
        if ttl_s > 0:
            self._remember(key, ttl_s, data)
        return data

    # ------------------------------------------------------------ catalog
    async def trending(self, limit: int = 24) -> list[dict]:
        d = await self._query(f"trending:{limit}", TTL_TRENDING, "Trending", Q_TRENDING, {"perPage": limit})
        return d["Page"]["media"] or []

    async def seasonal(self, season: str, year: int) -> list[dict]:
        d = await self._query(f"seasonal:{season}:{year}", TTL_SEASONAL, "Seasonal", Q_SEASONAL,
                              {"season": season, "year": year, "perPage": 50})
        return d["Page"]["media"] or []

    async def airing(self, start_ts: int, end_ts: int) -> list[dict]:
        d = await self._query(f"airing:{start_ts}:{end_ts}", TTL_SCHEDULE, "Airing", Q_AIRING,
                              {"start": start_ts, "end": end_ts, "perPage": 50})
        return [s for s in d["Page"]["airingSchedules"] or [] if s.get("media")]

    async def search(self, q: str, limit: int = 24) -> list[dict]:
        d = await self._query(f"search:{limit}:{q.strip().lower()}", TTL_SEARCH, "Search", Q_SEARCH,
                              {"search": q, "perPage": limit})
        return d["Page"]["media"] or []

    async def media(self, aid: int) -> dict:
        d = await self._query(f"media:{aid}", TTL_MEDIA, "Media", Q_MEDIA, {"id": aid})
        if not d.get("Media"):
            raise AniListError(f"AniList has no anime with id {aid}", 404)
        return d["Media"]

    async def info(self, aid: int, query: str, ttl_s: float) -> dict:
        """The anime page's full query (watchweb.animeinfo.Q_INFO): same cache, coalescing and backoff."""
        return await self._query(f"info:{aid}", ttl_s, "Info", query, {"id": aid})

    # ------------------------------------------------------------ covers (batched)
    async def covers(self, ids: list[int]) -> dict[int, dict]:
        """{id: {"poster", "banner"}} for the ids AniList knows; unknown ids are absent."""
        loop = asyncio.get_running_loop()
        now = time.time()
        found: dict[int, dict] = {}
        waits: dict[int, asyncio.Future] = {}
        for aid in dict.fromkeys(ids):
            hit = self._covers.get(aid)
            if hit is not None and hit[0] > now:
                found[aid] = hit[1]
                continue
            fut = self._cover_wait.get(aid)
            if fut is None:
                fut = self._cover_wait[aid] = loop.create_future()
            waits[aid] = fut
        if waits and (self._cover_task is None or self._cover_task.done()):
            self._cover_task = loop.create_task(self._flush_covers())
        results = await asyncio.gather(*waits.values(), return_exceptions=True)
        for aid, res in zip(waits, results):
            if isinstance(res, BaseException):
                raise res
            if res is not None:
                found[aid] = res
        return found

    async def _flush_covers(self):
        await asyncio.sleep(COVER_WINDOW_S)                     # let the rest of the page's cards join
        batch, self._cover_wait = self._cover_wait, {}          # new arrivals start the next batch
        self._cover_task = None
        ids = list(batch)

        async def chunk(part: list[int]):
            try:
                d = await self._query(f"covers:{part}", 0, "Covers", Q_COVERS,
                                      {"ids": part, "perPage": COVER_CHUNK})
                got = {m["id"]: m for m in d["Page"]["media"] or [] if m.get("id") in part}
                expires = time.time() + COVER_TTL_S
                for aid in part:
                    m = got.get(aid)
                    val = None
                    if m is not None:
                        val = {"poster": (m.get("coverImage") or {}).get("large"), "banner": m.get("bannerImage")}
                        self._covers[aid] = (expires, val)
                    if not batch[aid].done():
                        batch[aid].set_result(val)
            except Exception as e:  # noqa: BLE001 - every waiter of this chunk hears about it
                for aid in part:
                    if not batch[aid].done():
                        batch[aid].set_exception(e)
                        batch[aid].exception()
        try:
            await asyncio.gather(*(chunk(ids[i:i + COVER_CHUNK]) for i in range(0, len(ids), COVER_CHUNK)))
        finally:
            for fut in batch.values():                          # cancelled or crashed: nobody waits forever
                if not fut.done():
                    fut.cancel()
            if len(self._covers) > 5000:
                self._covers.clear()
