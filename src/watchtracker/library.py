"""Read models and user-driven corrections over the canonical database."""

from __future__ import annotations

import json
import time
import uuid

from . import identity as ident_mod
from . import progress, sync
from . import works as works_mod
from .config import Config
from .db import kv_get, kv_set, now_ms, transaction
from .model import resume_target
from .parse import normalize_title

# Up next: how long after the newest finished episode a show still counts as being watched.
UP_NEXT_DAYS = 45
_AUDIO_LANG_KEY = "anime.audio_lang."

TYPE_FILTERS = {
    "anime": "m.category = 'anime'",
    "movie": "m.kind = 'movie'",
    "series": "m.category = 'tv'",
    "tv": "m.category = 'tv'",
    "video": "m.kind = 'video'",
}

PERIODS = {"day": 1, "week": 7, "month": 30, "year": 365}


class NotFound(Exception):
    pass


def _media(conn, media_id: int):
    row = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if row is None:
        raise NotFound(f"no media with id {media_id}")
    return row


def history(conn, cfg: Config, *, incomplete=False, type_=None, limit=50) -> list[dict]:
    where = ["m.kind != 'series'", "m.merged_into IS NULL", "mp.last_watched_at IS NOT NULL"]
    if type_:
        if type_ not in TYPE_FILTERS:
            raise ValueError(f"unknown type {type_!r}; use one of {', '.join(TYPE_FILTERS)}")
        where.append(TYPE_FILTERS[type_])
    if incomplete:
        where.append("mp.latest_completed = 0 AND COALESCE(mp.resume_position, 0) >= ?")
    sql = ("SELECT m.*, mp.* FROM media m JOIN media_progress mp ON mp.media_id = m.id WHERE "
           + " AND ".join(where) + " ORDER BY mp.last_watched_at DESC LIMIT ?")
    params = ([cfg.tracking.resumable_min_seconds] if incomplete else []) + [limit]
    out = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d["label"] = ident_mod.display_label(conn, r["id"])
        d["resume_target"] = resume_target(r["resume_position"], bool(r["latest_completed"]),
                                           cfg.tracking.resume_completed)
        src = conn.execute(
            "SELECT source_app FROM playback_session WHERE media_id=? ORDER BY started_at DESC LIMIT 1",
            (r["id"],)).fetchone()
        d["source_app"] = src[0] if src else (r["resume_source"] or "")
        out.append(d)
    return out


def sessions(conn, *, type_=None, limit=50, media_id=None) -> list[dict]:
    where = ["s.state != 'failed'"]
    params: list = []
    if type_:
        where.append(TYPE_FILTERS[type_])
    if media_id is not None:
        where.append("s.media_id = ?")
        params.append(media_id)
    sql = ("SELECT s.*, m.id AS mid FROM playback_session s LEFT JOIN media m ON m.id = s.media_id WHERE "
           + " AND ".join(where) + " ORDER BY s.started_at DESC LIMIT ?")
    out = []
    for r in conn.execute(sql, params + [limit]).fetchall():
        d = dict(r)
        d["label"] = ident_mod.display_label(conn, r["mid"]) if r["mid"] else (r["raw_title"] or "?")
        out.append(d)
    return out


def resumable(conn, cfg: Config, limit=50) -> list[dict]:
    rows = conn.execute(
        "SELECT m.*, mp.* FROM media m JOIN media_progress mp ON mp.media_id = m.id"
        " WHERE m.kind != 'series' AND m.merged_into IS NULL AND mp.resume_position IS NOT NULL"
        " ORDER BY mp.resume_at DESC").fetchall()
    out = []
    for r in rows:
        target = resume_target(r["resume_position"], bool(r["latest_completed"]), cfg.tracking.resume_completed)
        if r["latest_completed"] and (cfg.tracking.resume_completed == "restart" or r["resume_source"] == "manual"):
            continue                                   # finished (a manual mark: whatever the resume policy)
        if target < cfg.tracking.resumable_min_seconds:
            continue
        d = dict(r)
        d["label"] = ident_mod.display_label(conn, r["id"])
        d["resume_target"] = target
        out.append(d)
        if len(out) >= limit:
            break
    return out


def up_next(conn, *, within_days: int = UP_NEXT_DAYS, limit: int = 100, started_s: float = 30.0) -> list[dict]:
    """Shows whose newest finished episode was recent and whose next one has not been
    started, newest first: the finished episode's row, plus `next_episode`. Not a
    list of everything unfinished, so a show left alone for a while drops off.
    `started_s`: the next episode counts as started (Continue watching lists it) from this position on;
    one opened for a few seconds stays up next, or the show would be in neither list."""
    since = now_ms() - within_days * 86_400_000
    rows = conn.execute(
        "SELECT m.*, mp.*, COALESCE(p.episode_count, m.episode_count) AS show_episodes"
        " FROM media m JOIN media_progress mp ON mp.media_id = m.id LEFT JOIN media p ON p.id = m.parent_id"
        " WHERE m.kind = 'episode' AND m.merged_into IS NULL AND m.parent_id IS NOT NULL"
        " AND m.episode_number IS NOT NULL AND mp.latest_completed = 1 AND mp.last_completed_at >= ?"
        " ORDER BY mp.last_completed_at DESC", (since,)).fetchall()
    out, seen = [], set()
    for r in rows:
        if r["parent_id"] in seen:
            continue
        seen.add(r["parent_id"])
        states = {(x["episode_number"]): x for x in conn.execute(
            "SELECT m.episode_number, mp.latest_completed, mp.resume_position FROM media m"
            " LEFT JOIN media_progress mp ON mp.media_id = m.id"
            " WHERE m.parent_id = ? AND COALESCE(m.season_number, 0) = COALESCE(?, 0) AND m.merged_into IS NULL",
            (r["parent_id"], r["season_number"])).fetchall()}
        n = int(r["episode_number"]) + 1
        while n in states and states[n]["latest_completed"]:   # after a rewatch: the first not yet finished
            n += 1
        if r["show_episodes"] and n > r["show_episodes"]:
            continue                                           # finished the show
        if n in states and (states[n]["resume_position"] or 0) >= started_s:
            continue                                           # already started: Continue watching has it
        d = dict(r)
        d["next_episode"] = n
        d["label"] = ident_mod.display_label(conn, r["id"])
        out.append(d)
        if len(out) >= limit:
            break
    return out


def episode_seen(conn, parent_id: int | None, season: int | None, episode: int) -> bool:
    """Whether this episode of the show was already finished or is in progress."""
    return conn.execute(
        "SELECT 1 FROM media m JOIN media_progress mp ON mp.media_id = m.id WHERE m.parent_id = ? AND m.merged_into IS NULL"
        " AND COALESCE(m.season_number, 0) = COALESCE(?, 0) AND m.episode_number = ?", (parent_id, season, episode)).fetchone() is not None


def audio_language(conn, anilist: int) -> str | None:
    """The dub language chosen for a show that offers several in one stream."""
    return kv_get(conn, f"{_AUDIO_LANG_KEY}{anilist}")


def set_audio_language(conn, anilist: int, lang: str | None) -> None:
    with transaction(conn):
        if lang:
            kv_set(conn, f"{_AUDIO_LANG_KEY}{anilist}", lang)
        else:
            conn.execute("DELETE FROM kv WHERE key = ?", (f"{_AUDIO_LANG_KEY}{anilist}",))


def search(conn, query: str, limit=50) -> list[dict]:
    q = normalize_title(query)
    like = f"%{q}%"
    rows = conn.execute(
        "SELECT DISTINCT m.id FROM media m LEFT JOIN media_alias a ON a.media_id = m.id"
        " WHERE m.merged_into IS NULL AND (m.title_norm LIKE ? OR a.alias_norm LIKE ? OR m.identity_key LIKE ?)"
        " ORDER BY m.updated_at DESC LIMIT ?", (like, like, f"%{query}%", limit)).fetchall()
    out = []
    for (mid,) in rows:
        m = _media(conn, mid)
        p = conn.execute("SELECT * FROM media_progress WHERE media_id=?", (mid,)).fetchone()
        out.append({"id": mid, "label": ident_mod.display_label(conn, mid), "kind": m["kind"],
                    "category": m["category"], "provisional": m["provisional"],
                    "watched": bool(p and p["watched"]), "sessions": p["session_count"] if p else 0,
                    "identity_key": m["identity_key"]})
    return out


def media_detail(conn, media_id: int) -> dict:
    m = _media(conn, media_id)
    d = {"media": dict(m), "label": ident_mod.display_label(conn, media_id)}
    if m["merged_into"]:
        d["merged_into"] = m["merged_into"]
    d["external_ids"] = [dict(r) for r in conn.execute(
        "SELECT namespace, value, source FROM media_external_id WHERE media_id=?", (media_id,))]
    d["aliases"] = [r[0] for r in conn.execute("SELECT alias FROM media_alias WHERE media_id=?", (media_id,))]
    d["sources"] = [dict(r) for r in conn.execute(
        "SELECT kind, locator, fingerprint, file_size, replayable, first_seen, last_seen FROM media_source"
        " WHERE media_id=? ORDER BY last_seen DESC", (media_id,))]
    d["tags"] = [r[0] for r in conn.execute("SELECT tag FROM media_tag WHERE media_id=?", (media_id,))]
    p = conn.execute("SELECT * FROM media_progress WHERE media_id=?", (media_id,)).fetchone()
    d["progress"] = dict(p) if p else None
    d["sessions"] = sessions(conn, media_id=media_id, limit=1000)
    d["completions"] = [dict(r) for r in conn.execute(
        "SELECT * FROM completion WHERE media_id=? ORDER BY completed_at", (media_id,))]
    d["imported"] = [dict(r) for r in conn.execute(
        "SELECT source, position, duration, completed, observed_at FROM imported_progress WHERE media_id=?"
        " ORDER BY observed_at", (media_id,))]
    d["children"] = [{"id": r[0], "label": ident_mod.display_label(conn, r[0])} for r in conn.execute(
        "SELECT id FROM media WHERE parent_id=? AND merged_into IS NULL ORDER BY season_number, episode_number",
        (media_id,))]
    d["pending"] = [dict(r) for r in conn.execute(
        "SELECT * FROM pending_reconciliation WHERE media_id=? AND resolved_at IS NULL", (media_id,))]
    return d


def stats(conn, period: str | None = None) -> dict:
    cutoff = 0
    if period and period != "all":
        if period not in PERIODS:
            raise ValueError(f"unknown period {period!r}; use day, week, month, year or all")
        cutoff = now_ms() - PERIODS[period] * 86400 * 1000
    base = ("FROM playback_session s LEFT JOIN media m ON m.id = s.media_id"
            " WHERE s.state IN ('ended','crashed','active') AND s.started_at >= ?")
    tot = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(s.active_seconds),0), COALESCE(SUM(s.media_seconds),0),"
        " COUNT(DISTINCT s.media_id) " + base, (cutoff,)).fetchone()
    by_cat = {r[0] or "unidentified": {"sessions": r[1], "active_seconds": r[2]} for r in conn.execute(
        "SELECT m.category, COUNT(*), SUM(s.active_seconds) " + base + " GROUP BY m.category", (cutoff,))}
    by_src = {r[0]: {"sessions": r[1], "active_seconds": r[2]} for r in conn.execute(
        "SELECT s.source_app, COUNT(*), SUM(s.active_seconds) " + base + " GROUP BY s.source_app", (cutoff,))}
    comp = conn.execute(
        "SELECT COUNT(*), SUM(m.kind='movie'), SUM(m.kind='episode'), SUM(COALESCE(s.is_rewatch,0)),"
        " COUNT(DISTINCT c.media_id) FROM completion c JOIN media m ON m.id = c.media_id"
        " LEFT JOIN playback_session s ON s.id = c.session_id WHERE c.completed_at >= ?", (cutoff,)).fetchone()
    top = [{"id": r[0], "label": ident_mod.display_label(conn, r[0]), "active_seconds": r[1]}
           for r in conn.execute(
               "SELECT COALESCE(m.parent_id, m.id) AS root, SUM(s.active_seconds) AS t " + base +
               " AND s.media_id IS NOT NULL GROUP BY root ORDER BY t DESC LIMIT 10", (cutoff,))]
    return {
        "period": period or "all",
        "sessions": tot[0], "viewing_seconds": tot[1], "media_seconds_played": tot[2],
        "distinct_titles": tot[3],
        "completions": comp[0] or 0, "completed_movies": comp[1] or 0, "completed_episodes": comp[2] or 0,
        "rewatches": comp[3] or 0, "distinct_completed": comp[4] or 0,
        "by_category": by_cat, "by_source": by_src, "top_titles": top,
    }


# --------------------------------------------------------------------------
# corrections (all preserve sessions)

def edit_media(conn, cfg, media_id: int, **changes) -> None:
    _media(conn, media_id)
    cols = {}
    if changes.get("title"):
        cols.update(title=changes["title"], title_norm=normalize_title(changes["title"]), title_source="user")
    for k in ("year", "season_number", "episode_number", "kind", "category"):
        if changes.get(k) is not None:
            cols[k] = changes[k]
    if not cols:
        return
    cols["provisional"] = 0
    cols["confidence"] = 1.0
    cols["updated_at"] = now_ms()
    with transaction(conn):
        conn.execute(f"UPDATE media SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?",
                     (*cols.values(), media_id))
        if changes.get("title"):
            ident_mod.add_alias(conn, media_id, changes["title"], "user")
        conn.execute("UPDATE pending_reconciliation SET resolved_at=? WHERE media_id=? AND resolved_at IS NULL",
                     (now_ms(), media_id))
        progress.recompute(conn, media_id, cfg)


def merge_media(conn, cfg, src_id: int, dst_id: int) -> dict:
    if src_id == dst_id:
        raise ValueError("cannot merge a record into itself")
    src, dst = _media(conn, src_id), _media(conn, dst_id)
    if ident_mod.follow_merges(conn, dst_id) == src_id:
        raise ValueError("that merge would create a cycle")
    if dst["merged_into"]:
        dst_id = ident_mod.follow_merges(conn, dst_id)
    now = now_ms()
    with transaction(conn):
        moved = conn.execute("UPDATE playback_session SET media_id=?, updated_at=? WHERE media_id=?",
                             (dst_id, now, src_id)).rowcount
        conn.execute("UPDATE completion SET media_id=? WHERE media_id=?", (dst_id, src_id))
        conn.execute("UPDATE imported_progress SET media_id=? WHERE media_id=?", (dst_id, src_id))
        conn.execute("UPDATE watchlist SET media_id=? WHERE media_id=?", (dst_id, src_id))
        conn.execute("UPDATE media SET parent_id=? WHERE parent_id=?", (dst_id, src_id))
        for r in conn.execute("SELECT * FROM media_source WHERE media_id=?", (src_id,)).fetchall():
            ident_mod.add_source(conn, dst_id, r["kind"], r["locator"], fingerprint=r["fingerprint"],
                                 file_size=r["file_size"], replayable=bool(r["replayable"]))
        for r in conn.execute("SELECT * FROM media_external_id WHERE media_id=?", (src_id,)).fetchall():
            ident_mod.add_external_id(conn, dst_id, r["namespace"], r["value"], r["source"])
        for r in conn.execute("SELECT alias, source FROM media_alias WHERE media_id=?", (src_id,)).fetchall():
            ident_mod.add_alias(conn, dst_id, r[0], r[1])
        conn.execute("INSERT OR IGNORE INTO media_tag(media_id, tag) SELECT ?, tag FROM media_tag WHERE media_id=?",
                     (dst_id, src_id))
        conn.execute("UPDATE media SET merged_into=?, updated_at=? WHERE id=?", (dst_id, now, src_id))
        conn.execute("DELETE FROM media_progress WHERE media_id=?", (src_id,))
        conn.execute("UPDATE pending_reconciliation SET resolved_at=? WHERE media_id=? AND resolved_at IS NULL",
                     (now, src_id))
        for (sid,) in conn.execute("SELECT id FROM playback_session WHERE media_id=? AND state IN ('ended','crashed')",
                                   (dst_id,)).fetchall():
            progress.finalize_session(conn, sid, cfg)
        progress.recompute(conn, dst_id, cfg)
        works_mod.sync(conn, [dst_id])
    return {"sessions_moved": moved, "into": dst_id, "from": src_id,
            "from_label": src["title"], "into_label": dst["title"]}


def split_session(conn, cfg, session_id: str, *, title: str | None = None) -> int:
    s = conn.execute("SELECT * FROM playback_session WHERE id=?", (session_id,)).fetchone()
    if s is None:
        raise NotFound(f"no session {session_id}")
    if s["media_id"] is None:
        raise ValueError("session has no media")
    old = _media(conn, s["media_id"])
    with transaction(conn):
        new_id = ident_mod.upsert_media(
            conn, key=f"user:{uuid.uuid4().hex}", kind=old["kind"], category=old["category"],
            title=title or old["title"], title_source="user" if title else old["title_source"],
            provenance="user-split", confidence=1.0 if title else old["confidence"],
            provisional=not title, year=old["year"], season_number=old["season_number"],
            episode_number=old["episode_number"], duration=s["duration"])
        conn.execute("UPDATE playback_session SET media_id=?, updated_at=? WHERE id=?",
                     (new_id, now_ms(), session_id))
        conn.execute("UPDATE completion SET media_id=? WHERE session_id=?", (new_id, session_id))
        if s["locator_kind"] == "file" and s["locator"]:
            ident_mod.add_source(conn, new_id, "file", s["locator"], replayable=True)
            conn.execute("DELETE FROM media_source WHERE media_id=? AND kind='file' AND locator=? COLLATE NOCASE",
                         (old["id"], s["locator"]))
        for mid in (old["id"], new_id):
            for (sid,) in conn.execute(
                    "SELECT id FROM playback_session WHERE media_id=? AND state IN ('ended','crashed')",
                    (mid,)).fetchall():
                progress.finalize_session(conn, sid, cfg)
            progress.recompute(conn, mid, cfg)
    return new_id


def link_anilist(conn, cfg, media_id: int, anilist_id: int, episode: float | None, title: str | None) -> dict:
    m = _media(conn, media_id)
    ident = {"src": "anime-sh", "anilist": anilist_id, "episode": episode,
             "title": title or m["title"]}
    if m["kind"] == "movie" and episode is None:
        ident["format"] = "MOVIE"
    with transaction(conn):
        target = ident_mod.resolve_anime_sh(conn, ident, duration=m["duration"])
    if target == media_id:
        return {"into": target, "sessions_moved": 0}
    return merge_media(conn, cfg, media_id, target)


def mark_watched(conn, cfg, media_id: int, watched: bool) -> str:
    """Record (or withdraw) a person's "I finished this". Marking a title whose newest state is
    already a completion adds nothing, so repeated clicks never stack completion records."""
    _media(conn, media_id)
    with transaction(conn):
        if watched:
            p = conn.execute("SELECT latest_completed FROM media_progress WHERE media_id=?", (media_id,)).fetchone()
            if p is not None and p["latest_completed"]:
                return "already completed"
            conn.execute("INSERT INTO completion(media_id, session_id, completed_at, basis, source)"
                         " VALUES (?, NULL, ?, 'manual', 'user')", (media_id, now_ms()))
            msg = "marked watched"
        else:
            n = conn.execute("DELETE FROM completion WHERE media_id=? AND source='user'", (media_id,)).rowcount
            sync.note_unwatched(conn, media_id)
            left = conn.execute("SELECT COUNT(*) FROM completion WHERE media_id=?", (media_id,)).fetchone()[0]
            msg = f"removed {n} manual completion(s)"
            if left:
                msg += f"; {left} tracked completion(s) remain (they are real viewings and are kept)"
        progress.recompute(conn, media_id, cfg)
    return msg


def _state_at(r) -> int:
    return max(r["resume_at"] or 0, r["last_completed_at"] or 0, r["last_watched_at"] or 0)


def _resume_lead(rows, cfg: Config):
    """Of several copies of one film / episode, the one whose state counts: the newest - except that a peek (a
    position under the resumable minimum, not a completion) does not take over from a copy with a real resume
    point or a completion (opening the Drive copy for 20 s does not lose the 1:10:00 watched on MovieBox)."""
    def real(r):
        return bool(r["latest_completed"]) or (r["resume_position"] or 0) >= cfg.tracking.resumable_min_seconds
    pool = [r for r in rows if real(r)] or list(rows)
    return max(pool, key=lambda r: (_state_at(r), bool(r["latest_completed"]), -r["id"]))


def resume_copy(conn, cfg: Config, ids) -> int | None:
    """`_resume_lead` over media ids (the website resumes a film's / episode's copies from there)."""
    ids = list(ids)
    if not ids:
        return None
    q = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT media_id AS id, resume_position, resume_at, latest_completed, last_completed_at,"
                        f" last_watched_at FROM media_progress WHERE media_id IN ({q})", ids).fetchall()
    return _resume_lead(rows, cfg)["id"] if rows else None


def work_progress(conn, cfg: Config, work_id: int) -> dict | None:
    """A film's status across all of its sources, by one rule: the newest state wins (a short peek at another copy
    aside, see `_resume_lead`). Each source's
    copy keeps its own resume point; the work is "completed" when the newest thing that happened to
    any copy is a completion (a tracked one, or a person's mark), "in progress" when it is a resumable
    position, and so on. Ties go to the completion, then to the oldest record, so the answer is the
    same however often it is asked."""
    ids = works_mod.members(conn, work_id)
    if not ids:
        return None
    q = ",".join("?" * len(ids))
    rows = conn.execute(
        "SELECT m.id, m.kind, m.duration AS media_duration, mp.resume_position, mp.resume_at, mp.resume_source,"
        " mp.latest_completed, mp.watched, mp.completion_count, mp.last_completed_at, mp.last_watched_at,"
        " mp.total_active_seconds, mp.session_count FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id"
        f" WHERE m.id IN ({q})", ids).fetchall()
    lead = _resume_lead(rows, cfg)
    target = resume_target(lead["resume_position"], bool(lead["latest_completed"]), cfg.tracking.resume_completed)
    if lead["latest_completed"]:
        status = "watched"
    elif target >= cfg.tracking.resumable_min_seconds:
        status = "in_progress"
    elif lead["session_count"] or lead["last_watched_at"]:
        status = "started"
    else:
        status = "unwatched"
    return {"work_id": work_id, "lead": lead["id"], "members": ids, "status": status,
            "completed": bool(lead["latest_completed"]), "completed_by": lead["resume_source"] if lead["latest_completed"] else None,
            "ever_completed": any(r["watched"] for r in rows),
            "completion_count": sum(r["completion_count"] or 0 for r in rows),
            "last_completed_at": max((r["last_completed_at"] or 0 for r in rows), default=0) or None,
            "last_watched_at": max((r["last_watched_at"] or 0 for r in rows), default=0) or None,
            "viewing_seconds": sum(r["total_active_seconds"] or 0 for r in rows),
            "session_count": sum(r["session_count"] or 0 for r in rows),
            "manual_marks": conn.execute(f"SELECT COUNT(*) FROM completion WHERE source='user' AND media_id IN ({q})",
                                         ids).fetchone()[0]}


def mark_work(conn, cfg: Config, work_id: int, completed: bool) -> dict:
    """Mark a film completed (or withdraw the manual marks) across all of its sources, in one
    transaction. Completing records ONE manual completion, on the copy watched most recently, and only
    when the film is not completed already - repeated requests change nothing. Withdrawing removes the
    manual marks of every copy; completions the tracker observed are real viewings and stay."""
    with transaction(conn):
        st = work_progress(conn, cfg, work_id)
        if st is None:
            raise NotFound(f"no work with id {work_id}")
        kind = conn.execute("SELECT kind FROM work WHERE id=?", (work_id,)).fetchone()[0]
        if kind != "movie":
            raise ValueError("only a film is marked completed as a whole; mark a series' episodes instead")
        if completed:
            if st["completed"]:
                return {"changed": False, "message": "already completed", "media_id": st["lead"]}
            conn.execute("INSERT INTO completion(media_id, session_id, completed_at, basis, source)"
                         " VALUES (?, NULL, ?, 'manual', 'user')", (st["lead"], now_ms()))
            progress.recompute(conn, st["lead"], cfg)
            return {"changed": True, "message": "marked completed", "media_id": st["lead"]}
        q = ",".join("?" * len(st["members"]))
        n = conn.execute(f"DELETE FROM completion WHERE source='user' AND media_id IN ({q})", st["members"]).rowcount
        for mid in st["members"]:
            sync.note_unwatched(conn, mid)
            progress.recompute(conn, mid, cfg)
        left = conn.execute(f"SELECT COUNT(*) FROM completion WHERE media_id IN ({q})", st["members"]).fetchone()[0]
        msg = f"removed {n} manual completion(s)" if n else "there was no manual completion to remove"
        if left:
            msg += f"; {left} tracked completion(s) remain (they are real viewings and are kept)"
        return {"changed": bool(n), "message": msg, "media_id": st["lead"]}


def set_tags(conn, media_id: int, add=(), remove=()) -> list[str]:
    _media(conn, media_id)
    with transaction(conn):
        for t in add:
            conn.execute("INSERT OR IGNORE INTO media_tag(media_id, tag) VALUES (?,?)", (media_id, t))
        for t in remove:
            conn.execute("DELETE FROM media_tag WHERE media_id=? AND tag=?", (media_id, t))
    return [r[0] for r in conn.execute("SELECT tag FROM media_tag WHERE media_id=?", (media_id,))]


def set_note(conn, media_id: int, note: str | None) -> None:
    _media(conn, media_id)
    with transaction(conn):
        conn.execute("UPDATE media SET note=?, updated_at=? WHERE id=?", (note, now_ms(), media_id))


# --------------------------------------------------------------------------
# watchlist

def watchlist_add(conn, title: str, media_id: int | None = None, note: str | None = None, *,
                  identity_key: str | None = None, kind: str | None = None, year: int | None = None,
                  found_in: str | None = None, artwork_url: str | None = None) -> dict:
    """Add an entry. With `identity_key` (a title found in MovieBox or AniList,
    possibly never played) the entry links to that media row once it exists,
    and adding the same title again returns the active entry instead of a
    duplicate ("existing": True). Title-only and media_id adds are unchanged."""
    matched = None
    if media_id is not None:
        _media(conn, media_id)
        matched = media_id
    elif identity_key is not None:
        row = conn.execute("SELECT id FROM media WHERE identity_key=?", (identity_key,)).fetchone()
        matched = ident_mod.follow_merges(conn, row[0]) if row else None
    else:
        rows = conn.execute("SELECT id FROM media WHERE title_norm=? AND merged_into IS NULL AND parent_id IS NULL",
                            (normalize_title(title),)).fetchall()
        if len(rows) == 1:
            matched = rows[0][0]
    with transaction(conn):
        if identity_key is not None:
            dup = conn.execute("SELECT id, media_id FROM watchlist WHERE removed_at IS NULL AND"
                               " (identity_key=? OR (? IS NOT NULL AND media_id=?)) ORDER BY added_at LIMIT 1",
                               (identity_key, matched, matched)).fetchone()
            if dup is not None:
                return {"id": dup["id"], "media_id": dup["media_id"], "existing": True}
        cur = conn.execute("INSERT INTO watchlist(media_id, title, note, added_at, identity_key, kind, year,"
                           " found_in, artwork_url) VALUES (?,?,?,?,?,?,?,?,?)",
                           (matched, title, note, now_ms(), identity_key, kind, year, found_in, artwork_url))
    return {"id": cur.lastrowid, "media_id": matched}


def watchlist_list(conn, include_removed=False) -> list[dict]:
    """Entries with their title's progress. An entry added by identity before the
    title was ever played picks up its media row (and progress) once it exists."""
    where = "" if include_removed else "WHERE w.removed_at IS NULL"
    out = []
    for r in conn.execute(f"SELECT w.* FROM watchlist w {where} ORDER BY w.added_at").fetchall():
        d = dict(r)
        mid = r["media_id"]
        if mid is None and r["identity_key"]:
            row = conn.execute("SELECT id FROM media WHERE identity_key=?", (r["identity_key"],)).fetchone()
            mid = ident_mod.follow_merges(conn, row[0]) if row else None
        d["media_id"] = mid
        p = conn.execute("SELECT watched, resume_position FROM media_progress WHERE media_id=?",
                         (mid,)).fetchone() if mid else None
        d["watched"], d["resume_position"] = (p["watched"], p["resume_position"]) if p else (None, None)
        d["label"] = ident_mod.display_label(conn, mid) if mid else r["title"]
        out.append(d)
    return out


def watchlist_remove(conn, entry_id: int) -> bool:
    with transaction(conn):
        return conn.execute("UPDATE watchlist SET removed_at=? WHERE id=? AND removed_at IS NULL",
                            (now_ms(), entry_id)).rowcount > 0


def pending(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM pending_reconciliation WHERE resolved_at IS NULL ORDER BY created_at")]


def fmt_time(ms) -> str:
    if not ms:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def to_json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


# --------------------------------------------------------------------------
# removing a title from the watch history

def _family(conn, media_id: int, *, whole_show: bool) -> tuple[dict, list[int]]:
    """The record to remove and every media id whose viewing goes with it:
    the show and all its episodes (or one episode), plus records merged into
    them."""
    m = _media(conn, ident_mod.follow_merges(conn, media_id))
    root = m
    if whole_show and m["parent_id"]:
        root = _media(conn, m["parent_id"])
    ids = {root["id"]}
    if whole_show:
        ids |= {r[0] for r in conn.execute("SELECT id FROM media WHERE parent_id=?", (root["id"],))}
    frontier = set(ids)
    while frontier:   # records that were merged into any of these
        q = ",".join("?" * len(frontier))
        found = {r[0] for r in conn.execute(f"SELECT id FROM media WHERE merged_into IN ({q})", tuple(frontier))}
        frontier = found - ids
        ids |= found
    return dict(root), sorted(ids)


REMOVED_KEY = "history.removed.{}"      # kv: when a title's viewing records were removed (ms)


def removed_at(conn, media_id: int) -> int:
    """When the viewing history of a record (or of its show) was last removed; 0 if never.
    App imports ignore anything the app observed before that, so a removed title
    is not brought back from MovieBox's or anime-sh's own history."""
    from .db import kv_get
    row = conn.execute("SELECT parent_id FROM media WHERE id=?", (media_id,)).fetchone()
    ids = [media_id] + ([row["parent_id"]] if row is not None and row["parent_id"] else [])
    return max(int(kv_get(conn, REMOVED_KEY.format(i), 0) or 0) for i in ids)


def _delete_viewing(conn, ids: list[int]) -> dict:
    """Inside a transaction: the viewing records of these media ids, plus a removal mark per id."""
    from .db import kv_set
    q = ",".join("?" * len(ids))
    sessions = [r[0] for r in conn.execute(
        f"SELECT id FROM playback_session WHERE media_id IN ({q}) OR original_media_id IN ({q})", (*ids, *ids))]
    sq = ",".join("?" * len(sessions)) or "NULL"
    counts = {"sessions": len(sessions)}
    if sessions:
        conn.execute(f"DELETE FROM session_segment WHERE session_id IN ({sq})", sessions)
        conn.execute(f"DELETE FROM session_event WHERE session_id IN ({sq})", sessions)
        conn.execute(f"DELETE FROM completion WHERE session_id IN ({sq})", sessions)
    counts["completions"] = conn.execute(f"DELETE FROM completion WHERE media_id IN ({q})", ids).rowcount
    counts["imported"] = conn.execute(f"DELETE FROM imported_progress WHERE media_id IN ({q})", ids).rowcount
    if sessions:
        conn.execute(f"DELETE FROM playback_session WHERE id IN ({sq})", sessions)
    conn.execute(f"DELETE FROM media_progress WHERE media_id IN ({q})", ids)
    now = now_ms()
    conn.execute(f"UPDATE pending_reconciliation SET resolved_at=? WHERE media_id IN ({q})"
                 " AND resolved_at IS NULL", (now, *ids))
    for i in ids:
        kv_set(conn, REMOVED_KEY.format(i), now)
    return counts


def remove_from_history(conn, cfg: Config, media_id: int, *, whole_show: bool = True) -> dict:
    """Delete the viewing records of a title: sessions (with their segments
    and events), completions, imported app progress and the derived progress.
    The media record itself, its watchlist entry and its identity mappings
    stay, so watching it again is recognised and counted afresh. Callers make
    a backup first (`watch history remove` does)."""
    root, ids = _family(conn, media_id, whole_show=whole_show)
    with transaction(conn):
        counts = _delete_viewing(conn, ids)
    return {"media_id": root["id"], "identity_key": root["identity_key"], "title": root["title"],
            "media_ids": ids, **counts}


def remove_titles(conn, cfg: Config, media_ids: list[int], *, whole_show: bool = False) -> dict:
    """remove_from_history for several records at once - e.g. one film's MovieBox and
    4KHDHub copies - in ONE transaction: all of them go, or (on any error) none."""
    roots, ids = [], set()
    for mid in media_ids:
        root, fam = _family(conn, mid, whole_show=whole_show)
        if root["id"] not in {r["id"] for r in roots}:
            roots.append(root)
        ids |= set(fam)
    ids = sorted(ids)
    with transaction(conn):
        counts = _delete_viewing(conn, ids)
    return {"removed": [{"media_id": r["id"], "identity_key": r["identity_key"], "title": r["title"]}
                        for r in roots], "media_ids": ids, **counts}
