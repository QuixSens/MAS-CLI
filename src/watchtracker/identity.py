"""Media identity: turning what a player session knows into a stable media id.

Priority (highest first):
  1. explicit identity supplied by the launching app (anime-sh: AniList id +
     episode; MovieBox-TUI: provider + subject id + season/episode);
  2. a file the project already knows (content fingerprint, or a path an app
     adapter registered, e.g. an anime-sh download);
  3. title/year/season/episode parsed from the file and folder names, accepted
     automatically only when the duration is compatible;
  4. a provisional record otherwise. Provisional records keep full history and
     can be corrected later (`watch media edit/link/merge/split`).

Two records are never merged because their titles look alike.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

from .db import now_ms
from .parse import normalize_title, parse_path
from .sanitize import locator_kind, sanitize_url

TITLE_RANK = {"user": 5, "app": 4, "metadata": 3, "filename": 2, "media-title": 1}

FP_CHUNK = 1 << 20   # 1 MiB from the start and from the end


# ---------------------------------------------------------------------------
# media rows

def follow_merges(conn: sqlite3.Connection, media_id: int | None) -> int | None:
    seen = set()
    while media_id is not None and media_id not in seen:
        seen.add(media_id)
        row = conn.execute("SELECT merged_into FROM media WHERE id=?", (media_id,)).fetchone()
        if row is None or row["merged_into"] is None:
            return media_id
        media_id = row["merged_into"]
    return media_id


def get_by_key(conn, key: str):
    return conn.execute("SELECT * FROM media WHERE identity_key=?", (key,)).fetchone()


def upsert_media(conn, *, key: str, kind: str, category: str, title: str,
                 title_source: str, provenance: str, confidence: float = 1.0,
                 provisional: bool = False, year=None, parent_id=None,
                 season_number=None, episode_number=None, episode_count=None,
                 duration=None) -> int:
    """Insert or refine the media row for an identity key; returns the id the
    key currently resolves to (following explicit merges)."""
    now = now_ms()
    title = (title or "").strip() or "Untitled"
    row = get_by_key(conn, key)
    if row is None:
        cur = conn.execute(
            "INSERT INTO media(kind, category, title, title_norm, title_source, year, parent_id,"
            " season_number, episode_number, episode_count, duration, identity_key, provisional,"
            " confidence, provenance, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (kind, category, title, normalize_title(title), title_source, year, parent_id,
             season_number, episode_number, episode_count, duration, key, int(provisional),
             confidence, provenance, now, now))
        mid = cur.lastrowid
        add_alias(conn, mid, title, title_source)
        return mid
    mid = row["id"]
    updates = {}
    if TITLE_RANK.get(title_source, 0) > TITLE_RANK.get(row["title_source"], 0) and title != row["title"]:
        updates.update(title=title, title_norm=normalize_title(title), title_source=title_source)
    if year and not row["year"]:
        updates["year"] = year
    if episode_count and row["episode_count"] != episode_count:
        updates["episode_count"] = episode_count
    if duration and (not row["duration"] or abs(row["duration"] - duration) > 1):
        updates["duration"] = duration
    if parent_id and not row["parent_id"]:
        updates["parent_id"] = parent_id
    if updates:
        updates["updated_at"] = now
        cols = ", ".join(f"{k}=?" for k in updates)
        conn.execute(f"UPDATE media SET {cols} WHERE id=?", (*updates.values(), mid))
    add_alias(conn, mid, title, title_source)
    return follow_merges(conn, mid)


def add_alias(conn, media_id: int, alias: str | None, source: str) -> None:
    if not alias or not alias.strip():
        return
    conn.execute(
        "INSERT OR IGNORE INTO media_alias(media_id, alias, alias_norm, source) VALUES (?,?,?,?)",
        (media_id, alias.strip()[:500], normalize_title(alias), source))


def add_external_id(conn, media_id: int, namespace: str, value, source: str) -> None:
    if value is None or value == "":
        return
    conn.execute(
        "INSERT OR IGNORE INTO media_external_id(media_id, namespace, value, source, created_at)"
        " VALUES (?,?,?,?,?)", (media_id, namespace, str(value), source, now_ms()))


def add_source(conn, media_id: int, kind: str, locator: str, *, fingerprint=None,
               file_size=None, replayable=False) -> None:
    now = now_ms()
    conn.execute(
        "INSERT INTO media_source(media_id, kind, locator, fingerprint, file_size, replayable,"
        " first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(media_id, kind, locator) DO UPDATE SET last_seen=excluded.last_seen,"
        " fingerprint=COALESCE(excluded.fingerprint, media_source.fingerprint),"
        " file_size=COALESCE(excluded.file_size, media_source.file_size),"
        " replayable=MAX(media_source.replayable, excluded.replayable)",
        (media_id, kind, locator, fingerprint, file_size, int(replayable), now, now))


def flag(conn, kind: str, detail: str, media_id=None, session_id=None) -> None:
    conn.execute(
        "INSERT INTO pending_reconciliation(kind, media_id, session_id, detail, created_at)"
        " VALUES (?,?,?,?,?)", (kind, media_id, session_id, detail, now_ms()))


# ---------------------------------------------------------------------------
# file fingerprints

def fingerprint(conn, path: str) -> str | None:
    """sha256 over size + first and last MiB. Cached by (path, size, mtime)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    row = conn.execute(
        "SELECT fingerprint FROM file_fingerprint WHERE path=? AND size=? AND mtime_ns=?",
        (path, st.st_size, st.st_mtime_ns)).fetchone()
    if row:
        return row[0]
    h = hashlib.sha256()
    h.update(str(st.st_size).encode())
    try:
        with open(path, "rb") as f:
            h.update(f.read(FP_CHUNK))
            if st.st_size > 2 * FP_CHUNK:
                f.seek(-FP_CHUNK, os.SEEK_END)
                h.update(f.read(FP_CHUNK))
    except OSError:
        return None
    fp = "sha256:" + h.hexdigest()
    conn.execute(
        "INSERT OR REPLACE INTO file_fingerprint(path, size, mtime_ns, fingerprint, computed_at)"
        " VALUES (?,?,?,?,?)", (path, st.st_size, st.st_mtime_ns, fp, now_ms()))
    return fp


def durations_compatible(a, b) -> bool:
    if not a or not b:
        return True
    return abs(a - b) <= max(90.0, 0.05 * max(a, b))


# ---------------------------------------------------------------------------
# resolvers

def _fmt_ep(ep) -> str:
    ep = float(ep)
    return str(int(ep)) if ep.is_integer() else f"{ep:g}"


def resolve_anime_sh(conn, ident: dict, *, duration=None, media_title=None) -> int:
    aid = ident.get("anilist")
    mal = ident.get("mal")
    base = f"anilist:{int(aid)}" if aid else f"mal:{int(mal)}"
    title = ident.get("title") or media_title or base
    year = ident.get("year")
    fmt = (ident.get("format") or "").upper()
    ep = ident.get("episode")
    eps = ident.get("episodes")
    if fmt == "MOVIE" and (eps in (None, 1)):
        mid = upsert_media(conn, key=base, kind="movie", category="anime", title=title,
                           title_source="app", provenance="anime-sh", year=year,
                           duration=duration)
        series_id = mid
    else:
        series_id = upsert_media(conn, key=base, kind="series", category="anime", title=title,
                                 title_source="app", provenance="anime-sh", year=year,
                                 episode_count=eps)
        if ep is None:
            mid = series_id
        else:
            mid = upsert_media(conn, key=f"{base}:e{_fmt_ep(ep)}", kind="episode", category="anime",
                               title=title, title_source="app", provenance="anime-sh",
                               parent_id=series_id, episode_number=float(ep), year=year,
                               duration=duration)
    if aid:
        add_external_id(conn, series_id, "anilist", int(aid), "anime-sh")
    if mal:
        add_external_id(conn, series_id, "mal", int(mal), "anime-sh")
    for alt in ident.get("aliases") or []:
        add_alias(conn, series_id, alt, "app")
    return mid


def resolve_moviebox(conn, ident: dict, *, duration=None, media_title=None) -> int:
    provider = str(ident.get("provider") or "moviebox").strip().lower() or "moviebox"
    subject = str(ident.get("subject_id") or "").strip()
    season = int(ident.get("season") or 0)
    episode = int(ident.get("episode") or 0)
    stype = ident.get("stype")
    title = ident.get("title")
    title_source = "app" if title else "media-title"
    title = title or media_title or f"MovieBox {subject}"
    year = None
    ry = str(ident.get("release_year") or "")[:4]
    if ry.isdigit():
        year = int(ry)
    base = f"moviebox:{provider}:{subject}"
    is_series = stype == 2 or season > 0 or episode > 0
    if not is_series:
        mid = upsert_media(conn, key=base, kind="movie", category="film", title=title,
                           title_source=title_source, provenance="moviebox", year=year,
                           duration=duration)
        series_id = mid
    else:
        series_id = upsert_media(conn, key=base, kind="series", category="tv", title=title,
                                 title_source=title_source, provenance="moviebox", year=year)
        mid = upsert_media(conn, key=f"{base}:s{season}e{episode}", kind="episode", category="tv",
                           title=title, title_source=title_source, provenance="moviebox",
                           parent_id=series_id, season_number=season,
                           episode_number=float(episode), year=year, duration=duration)
    add_external_id(conn, series_id, f"moviebox:{provider}", subject, "moviebox")
    return mid


def _local_key(parsed, title_norm: str) -> str:
    key = f"local:{title_norm}"
    if parsed.year:
        key += f":y{parsed.year}"
    if parsed.kind == "episode":
        if parsed.season is not None:
            key += f":s{parsed.season}"
        key += f":e{_fmt_ep(parsed.episode)}"
    return key


def resolve_file(conn, path: str, *, size=None, duration=None, media_title=None,
                 tags=None, session_id=None) -> int:
    # 1. known file content
    fp = fingerprint(conn, path)
    if fp:
        row = conn.execute(
            "SELECT media_id FROM media_source WHERE fingerprint=? ORDER BY last_seen DESC LIMIT 1",
            (fp,)).fetchone()
        if row:
            mid = follow_merges(conn, row["media_id"])
            add_source(conn, mid, "file", path, fingerprint=fp, file_size=size, replayable=True)
            return mid
    # 2. a path registered by an app adapter or seen before
    row = conn.execute(
        "SELECT media_id FROM media_source WHERE kind='file' AND locator=? COLLATE NOCASE"
        " ORDER BY last_seen DESC LIMIT 1", (path,)).fetchone()
    if row:
        mid = follow_merges(conn, row["media_id"])
        add_source(conn, mid, "file", path, fingerprint=fp, file_size=size, replayable=True)
        return mid

    # 3. parsed names
    parsed = parse_path(path)
    title = parsed.title
    title_source = "filename"
    tag_title = (tags or {}).get("title")
    if not title and tag_title:
        title, title_source = tag_title, "metadata"
    if not title and media_title:
        title, title_source = media_title, "media-title"
    title = title or Path(path).stem
    norm = normalize_title(title) or hashlib.sha1(path.lower().encode()).hexdigest()[:12]
    kind = parsed.kind
    category = parsed.category
    key = _local_key(parsed, norm)
    provisional = parsed.confidence < 0.7

    parent_id = None
    if kind == "episode":
        pkey = f"local:{norm}" + (f":y{parsed.year}" if parsed.year else "")
        parent_id = upsert_media(conn, key=pkey, kind="series", category=category, title=title,
                                 title_source=title_source, provenance="filename",
                                 confidence=parsed.confidence, provisional=True, year=parsed.year)

    existing = get_by_key(conn, key)
    if existing is not None:
        target = follow_merges(conn, existing["id"])
        trow = conn.execute("SELECT duration FROM media WHERE id=?", (target,)).fetchone()
        if durations_compatible(trow["duration"] if trow else None, duration):
            add_source(conn, target, "file", path, fingerprint=fp, file_size=size, replayable=True)
            return target
        # Same parsed name, clearly different content: keep them apart.
        n = 2
        while get_by_key(conn, f"{key}#{n}") is not None:
            cand = get_by_key(conn, f"{key}#{n}")
            if durations_compatible(cand["duration"], duration):
                tid = follow_merges(conn, cand["id"])
                add_source(conn, tid, "file", path, fingerprint=fp, file_size=size, replayable=True)
                return tid
            n += 1
        key = f"{key}#{n}"
        provisional = True
        flag(conn, "ambiguous-identity",
             f"{Path(path).name}: same parsed name as media {existing['id']} but a different "
             f"duration ({duration and round(duration)}s vs {trow and trow['duration'] and round(trow['duration'])}s); "
             "kept as a separate record", media_id=existing["id"], session_id=session_id)

    mid = upsert_media(conn, key=key, kind=kind, category=category, title=title,
                       title_source=title_source, provenance="filename",
                       confidence=parsed.confidence, provisional=provisional, year=parsed.year,
                       parent_id=parent_id, season_number=parsed.season,
                       episode_number=parsed.episode, duration=duration)
    if tag_title and tag_title != title:
        add_alias(conn, mid, tag_title, "metadata")
    if fp:
        add_external_id(conn, mid, "file-sha256", fp.split(":", 1)[1], "tracker")
    add_source(conn, mid, "file", path, fingerprint=fp, file_size=size, replayable=True)
    return mid


def resolve_url(conn, locator: str, *, stripped=False, duration=None, media_title=None) -> int:
    clean, removed = sanitize_url(locator)
    removed = removed or bool(stripped)
    title = media_title if media_title and media_title != locator else clean
    mid = upsert_media(conn, key=f"url:{clean}", kind="video", category="other", title=title,
                       title_source="media-title", provenance="url", confidence=0.5,
                       provisional=True, duration=duration)
    add_source(conn, mid, "url", clean, replayable=not removed)
    return mid


def resolve_other(conn, locator: str, *, duration=None, media_title=None) -> int:
    clean = locator if len(locator) < 300 else hashlib.sha1(locator.encode()).hexdigest()
    title = media_title or clean
    mid = upsert_media(conn, key=f"other:{clean}", kind="video", category="other", title=title,
                       title_source="media-title", provenance="locator", confidence=0.3,
                       provisional=True, duration=duration)
    add_source(conn, mid, "other", clean, replayable=True)
    return mid


def resolve_drive(conn, ident: dict, *, duration=None, media_title=None) -> int:
    """A file in the user's Google Drive played through the website's local rclone server. Named like a
    local file (title, year, SxxEyy parsed from the Drive path) under `drive:` keys, so it joins the
    film's or show's work by title; `drive:<file id>` (an "other" source) says which Drive file it was."""
    file_id = str(ident.get("file_id") or "").strip()[:64]
    path = str(ident.get("path") or "").strip()
    parsed = parse_path(path) if path else None
    if parsed is None or not parsed.title:
        return resolve_other(conn, f"drive:{file_id}", duration=duration, media_title=media_title)
    if parsed.kind not in ("movie", "episode"):     # "Inception.mkv": My Drive holds films and shows
        parsed.kind, parsed.category = "movie", "film"
    title = parsed.title
    norm = normalize_title(title) or hashlib.sha1(path.lower().encode()).hexdigest()[:12]
    key = "drive:" + _local_key(parsed, norm).split(":", 1)[1]
    parent_id = None
    if parsed.kind == "episode":
        pkey = f"drive:{norm}" + (f":y{parsed.year}" if parsed.year else "")
        parent_id = upsert_media(conn, key=pkey, kind="series", category=parsed.category, title=title,
                                 title_source="filename", provenance="drive", confidence=parsed.confidence,
                                 provisional=True, year=parsed.year)
    existing = get_by_key(conn, key)
    if existing is not None and not durations_compatible(existing["duration"], duration):
        key = f"{key}#{file_id[:12]}"          # same name, another cut: a record of its own
    mid = upsert_media(conn, key=key, kind=parsed.kind, category=parsed.category, title=title,
                       title_source="filename", provenance="drive", confidence=parsed.confidence,
                       provisional=parsed.confidence < 0.7, year=parsed.year, parent_id=parent_id,
                       season_number=parsed.season, episode_number=parsed.episode, duration=duration)
    if media_title and media_title != title:
        add_alias(conn, mid, media_title, "media-title")
    if file_id:
        add_source(conn, mid, "other", f"drive:{file_id}", replayable=False)
    return mid


YOUTUBE_ID = re.compile(r"^[\w-]{6,20}$")


def resolve_youtube(conn, ident: dict, *, duration=None, media_title=None) -> int:
    """A YouTube video played through yt-dlp. In a playlist the website treats as a show it is an episode of
    `youtube:list:<playlist id>`; otherwise a video of its own. `youtube:<video id>` either way, and its address as
    a replayable source."""
    vid = str(ident.get("video") or "")
    if not YOUTUBE_ID.match(vid):
        return resolve_other(conn, f"youtube:{vid[:40]}", duration=duration, media_title=media_title)
    title = str(ident.get("title") or media_title or vid).strip()[:300]
    show = str(ident.get("show") or "").strip()[:300]
    plid = str(ident.get("list") or "")
    if show and re.match(r"^[\w-]{10,64}$", plid):
        season = ident.get("season") if isinstance(ident.get("season"), int) and ident["season"] > 0 else 1
        ep = ident.get("episode") if isinstance(ident.get("episode"), (int, float)) and ident["episode"] > 0 else None
        parent = upsert_media(conn, key=f"youtube:list:{plid}", kind="series", category="tv", title=show,
                              title_source="app", provenance="youtube", confidence=0.9)
        mid = upsert_media(conn, key=f"youtube:{vid}", kind="episode", category="tv", title=show,
                           title_source="app", provenance="youtube", confidence=0.9, parent_id=parent,
                           season_number=season, episode_number=ep, duration=duration)
        add_alias(conn, mid, title, "media-title")
    else:
        mid = upsert_media(conn, key=f"youtube:{vid}", kind="video", category="other", title=title,
                           title_source="app", provenance="youtube", confidence=0.9, duration=duration)
    add_source(conn, mid, "url", f"https://www.youtube.com/watch?v={vid}", replayable=True)
    return mid


def resolve_session(conn, *, identity: dict | None, locator: str | None, locator_abs: str | None,
                    stripped: bool, size=None, duration=None, media_title=None, tags=None,
                    session_id=None) -> tuple[int | None, str]:
    """Returns (media_id, how)."""
    if identity:
        src = identity.get("src")
        if src == "anime-sh" and (identity.get("anilist") or identity.get("mal")):
            return resolve_anime_sh(conn, identity, duration=duration, media_title=media_title), "anime-sh"
        if src == "moviebox" and identity.get("subject_id"):
            return resolve_moviebox(conn, identity, duration=duration, media_title=media_title), "moviebox"
        if src == "drive" and (identity.get("path") or identity.get("file_id")):
            return resolve_drive(conn, identity, duration=duration, media_title=media_title), "drive"
        if src == "youtube" and identity.get("video"):
            return resolve_youtube(conn, identity, duration=duration, media_title=media_title), "youtube"
    kind = locator_kind(locator)
    if kind == "file" and locator_abs:
        return resolve_file(conn, locator_abs, size=size, duration=duration,
                            media_title=media_title, tags=tags, session_id=session_id), "file"
    if kind == "url" and locator:
        return resolve_url(conn, locator, stripped=stripped, duration=duration,
                           media_title=media_title), "url"
    if locator:
        return resolve_other(conn, locator, duration=duration, media_title=media_title), "other"
    return None, "none"


def display_label(conn, media_id: int) -> str:
    row = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if row is None:
        return f"#{media_id}"
    title = row["title"]
    if row["parent_id"]:
        p = conn.execute("SELECT title FROM media WHERE id=?", (row["parent_id"],)).fetchone()
        if p:
            title = p["title"]
    parts = [title]
    if row["year"] and row["kind"] in ("movie", "series"):
        parts.append(f"({row['year']})")
    if row["kind"] == "episode":
        ep = row["episode_number"]
        ep_s = _fmt_ep(ep) if ep is not None else "?"
        if row["season_number"]:
            parts.append(f"S{row['season_number']:02d}E{ep_s.zfill(2)}")
        else:
            parts.append(f"E{ep_s}")
    return " ".join(parts)


def identity_json(ident: dict | None) -> str | None:
    if not ident:
        return None
    return json.dumps(ident, ensure_ascii=False, sort_keys=True)
