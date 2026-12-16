"""Shape tracker rows into the website's JSON. Read-only; every number comes
from watch.db as the tracker computed it (resume, viewing time, coverage,
completions) - nothing is recalculated here except display ratios."""

from __future__ import annotations

import json
import re

from watchtracker import actions
from watchtracker.identity import display_label
from watchtracker.model import resume_target

ORIGINS = (("anilist:", "anime"), ("mal:", "anime"), ("moviebox:", "moviebox"), ("local:", "local"),
           ("drive:", "drive"), ("youtube:", "youtube"), ("url:", "url"), ("other:", "other"))
# Where a title is resumed in Phase 1. Anime and MovieBox titles are listed
# and tracked like everything else, but are played from their apps until the
# website integrates them (Phases 2 and 3).
PLAY_ELSEWHERE = {"anime": "Not available on this device.", "moviebox": "Not available on this device."}
# Set by the app: whether anime-sh runs inside the website (Phase 2), and
# whether the MovieBox bridge is built (Phase 3: MovieBox and 4KHDHub titles).
ANIME_IN_WEB = {"enabled": False}
VIDEO_IN_WEB = {"enabled": False}
# Set by the app: whether My Drive plays here (not on the TV).
DRIVE_IN_WEB = {"enabled": False}
# Set by the app: whether YouTube plays here (the computer, through yt-dlp).
YOUTUBE_IN_WEB = {"enabled": False}
VIDEO_PROVIDERS = ("moviebox", "fourkhdhub", "hdhub4u", "moviesdrive", "movies4u", "dudefilms", "kmmovies", "vegamovies", "rogmovies", "zinkmovies", "cinevood")
# Set by the app: the artwork index (None until then, e.g. views used on their own).
ARTWORK = {"index": None}
_ANIME_KEY = re.compile(r"anilist:(\d+)")
_EP_KEY = re.compile(r"(anilist:\d+|moviebox:[^:]+:.+?):(?:e[\d.]+|s\d+e\d+)")


def origin_of(identity_key: str | None) -> str:
    for prefix, name in ORIGINS:
        if (identity_key or "").startswith(prefix):
            return name
    return "other"


def provider_of(identity_key: str | None) -> str | None:
    """The MovieBox-TUI provider in moviebox:<provider>:<subject> keys (moviebox, fourkhdhub, ...)."""
    parts = (identity_key or "").split(":")
    return parts[1] if len(parts) > 2 and parts[0] == "moviebox" else None


def _ratio(a, b):
    if not a or not b or b <= 0:
        return 0.0
    return max(0.0, min(1.0, float(a) / float(b)))


def item(conn, cfg, row, works=None) -> dict:
    """One title (movie, episode or video) with its progress. With `works`
    (watchtracker.works), a show with no artwork of its own borrows the
    poster another source's copy of it has."""
    r = dict(row)
    mid = r.get("id") or r.get("media_id")
    key = r.get("identity_key")
    duration = r.get("duration")
    target = resume_target(r.get("resume_position"), bool(r.get("latest_completed")), cfg.tracking.resume_completed)
    watched = bool(r.get("watched"))
    status = "watched" if r.get("latest_completed") else ("in_progress" if (r.get("resume_position") or 0) >=
                                                          cfg.tracking.resumable_min_seconds else "started")
    if r.get("session_count") in (0, None) and not r.get("last_watched_at"):
        status = "unwatched"
    origin = origin_of(key)
    show, show_key = show_of(conn, r, mid, key)
    index = ARTWORK["index"]
    work_id = works.work_id(show["id"]) if works is not None else None
    film = r.get("kind") == "movie" or (r.get("kind") == "video" and origin == "local")   # a feature-length file
    # A film with a work can always ask for a poster: another source's copy, or the work's metadata.
    resolvable = show["anime"] is not None or (show["video"] is not None and VIDEO_IN_WEB["enabled"]) \
        or (work_id is not None and film and origin in ("local", "drive"))
    alt = [works.titles[m].key for m in works.members(show["id"]) if m != show["id"] and m in works.titles] \
        if works is not None else []
    if origin == "youtube" and key:
        alt.append(key)                                   # an episode of a playlist: its own video's picture
    if work_id is not None and works.imdb.get(work_id):
        alt.append(f"imdb:{works.imdb[work_id]}")          # the poster found for the film itself
    artwork, backdrop, thumb = index.paths(show_key, show["id"], resolvable, alt) if index is not None         else (None, None, None)
    return {
        "show": show, "artwork": artwork, "backdrop": backdrop, "thumb": thumb,
        # a still from the file itself, for local titles: shown (and labelled) only when no poster loads
        "frame": f"/api/v1/frame/{mid}" if origin in ("local", "drive") and r.get("kind") in ("movie", "episode", "video") else None,
        "work_id": work_id if film and show["anime"] is None else None,     # an anime film opens its anime page
        "group": f"m{mid}", "copies": [],
        "id": mid, "label": r.get("label") or display_label(conn, mid), "title": r.get("title"),
        "kind": r.get("kind"), "category": r.get("category"), "year": r.get("year"),
        "season": r.get("season_number"), "episode": r.get("episode_number"), "parent_id": r.get("parent_id"),
        "origin": origin, "provider": provider_of(key), "provisional": bool(r.get("provisional")),
        "duration": duration, "resume_position": r.get("resume_position"), "resume_target": target,
        "progress": _ratio(target, duration), "coverage_seconds": r.get("coverage_seconds") or 0,
        "coverage": _ratio(r.get("coverage_seconds"), duration), "watched": watched,
        "completion_count": r.get("completion_count") or 0, "status": status,
        "last_watched_at": r.get("last_watched_at"), "viewing_seconds": r.get("total_active_seconds") or 0,
        "session_count": r.get("session_count") or 0, "source_app": r.get("source_app"),
        "play": play_capability(conn, cfg, mid, origin),
    }


def show_of(conn, r: dict, mid, key) -> tuple[dict, str | None]:
    """The show a row belongs to (a series for an episode, else the row itself) and its artwork key."""
    parent_id = r.get("parent_id")
    title, show_id, show_key = r.get("title"), mid, key
    if parent_id:
        p = conn.execute("SELECT title, identity_key FROM media WHERE id=?", (parent_id,)).fetchone()
        show_id = parent_id
        if p is not None:
            title, show_key = p["title"], p["identity_key"]
    elif key and _EP_KEY.fullmatch(key):             # an episode row whose series row is missing
        show_key = _EP_KEY.fullmatch(key).group(1)
    m = _ANIME_KEY.fullmatch(show_key or "")
    parts = (show_key or "").split(":", 2)
    video = {"provider": parts[1], "subject": parts[2]} if len(parts) == 3 and parts[0] == "moviebox" \
        and parts[1] in VIDEO_PROVIDERS else None
    return {"id": show_id, "title": title, "anime": int(m.group(1)) if m else None, "video": video}, show_key


def play_capability(conn, cfg, media_id, origin) -> dict:
    if origin == "anime" and ANIME_IN_WEB["enabled"]:
        return {"web": True, "reason": None}
    if origin == "moviebox" and VIDEO_IN_WEB["enabled"]:
        row = conn.execute("SELECT identity_key, kind FROM media WHERE id=?", (media_id,)).fetchone()
        if row is not None and row["kind"] in ("movie", "episode") and provider_of(row["identity_key"]) in VIDEO_PROVIDERS:
            return {"web": True, "reason": None}
        return {"web": False, "reason": "Not available to play here."}
    if origin in PLAY_ELSEWHERE:
        return {"web": False, "reason": PLAY_ELSEWHERE[origin]}
    plan = actions.resume_plan(conn, cfg, media_id)
    if plan is None:
        return {"web": False, "reason": "Not available to play here."}
    if plan.route == "mpv" and plan.target_kind == "file":
        return {"web": True, "reason": None}
    if plan.route == "drive":
        if not DRIVE_IN_WEB["enabled"]:
            return {"web": False, "reason": "Available on your computer."}
        return {"web": True, "reason": None}
    if plan.route == "youtube":
        return {"web": True, "reason": None} if YOUTUBE_IN_WEB["enabled"] else {"web": False, "reason": "Available on your computer."}
    if plan.route == "mpv":
        return {"web": False, "reason": "Not available to play here."}
    return {"web": False, "reason": "This video was moved or deleted."}


def media_detail(conn, cfg, d: dict, works=None) -> dict:
    """library.media_detail plus display fields."""
    m = d["media"]
    p = d.get("progress") or {}
    base = item(conn, cfg, {**m, **{k: v for k, v in p.items() if k != "media_id"}, "label": d["label"]}, works)
    coverage = []
    try:
        coverage = json.loads(p.get("coverage_json") or "[]")
    except ValueError:
        pass
    base.update({
        "identity_key": m["identity_key"], "aliases": d["aliases"], "tags": d["tags"],
        "external_ids": d["external_ids"],
        "sources": [{"kind": s["kind"], "locator": s["locator"], "replayable": bool(s["replayable"]),
                     "last_seen": s["last_seen"]} for s in d["sources"]],
        "coverage_intervals": coverage,
        "sessions": [session(s) for s in d["sessions"]],
        "completions": [{"at": c["completed_at"], "basis": c["basis"], "source": c["source"],
                         "session_id": c["session_id"]} for c in d["completions"]],
        "children": d["children"], "pending": len(d["pending"]),
    })
    return base


def session(s) -> dict:
    s = dict(s)
    return {"id": s["id"], "media_id": s.get("media_id"), "label": s.get("label"),
            "source_app": s.get("source_app"), "launcher": s.get("launcher"),
            "started_at": s.get("started_at"), "ended_at": s.get("ended_at"),
            "start_position": s.get("start_position"), "last_position": s.get("last_position"),
            "duration": s.get("duration"), "viewing_seconds": s.get("active_seconds") or 0,
            "content_seconds": s.get("media_seconds") or 0, "seeks": s.get("seek_count") or 0,
            "pauses": s.get("pause_count") or 0, "speed": s.get("speed"), "state": s.get("state"),
            "end_reason": s.get("end_reason"), "end_cause": s.get("end_cause"), "completed": bool(s.get("completed")),
            "completion_note": s.get("completion_note"), "rewatch": bool(s.get("is_rewatch"))}
