"""Derived per-media state: resume position, coverage, completion, totals.

`recompute()` is a pure function of the sessions, segments, completions and
imported progress of one media item, so it is safe to run as often as needed
and `watch rebuild` can regenerate the whole table from the raw records.
"""

from __future__ import annotations

import json

from .config import Config
from .db import now_ms
from .model import clip_intervals, covered_seconds, evaluate_completion, merge_intervals, valid_duration


def _segments_for_sessions(conn, session_ids):
    if not session_ids:
        return []
    qs = ",".join("?" * len(session_ids))
    return [(r[0], r[1]) for r in conn.execute(
        f"SELECT start_pos, end_pos FROM session_segment WHERE session_id IN ({qs})",
        tuple(session_ids))]


def finalize_session(conn, session_id: str, cfg: Config) -> None:
    """Evaluate completion for a session that has ended (or crashed) and record
    a completion row if it completed. Idempotent."""
    s = conn.execute("SELECT * FROM playback_session WHERE id=?", (session_id,)).fetchone()
    if s is None or s["media_id"] is None or s["state"] not in ("ended", "crashed"):
        return
    mid = s["media_id"]
    prev = conn.execute(
        "SELECT MAX(completed_at) FROM completion WHERE media_id=? AND completed_at <= ?"
        " AND (session_id IS NULL OR session_id != ?)",
        (mid, s["started_at"], session_id)).fetchone()[0]
    cycle = [r[0] for r in conn.execute(
        "SELECT id FROM playback_session WHERE media_id=? AND state IN ('ended','crashed','active')"
        " AND started_at <= ? AND started_at > ?",
        (mid, s["started_at"], prev if prev is not None else -1))]
    if session_id not in cycle:
        cycle.append(session_id)
    duration = s["duration"]
    if not valid_duration(duration):
        row = conn.execute("SELECT duration FROM media WHERE id=?", (mid,)).fetchone()
        duration = row["duration"] if row else None
    res = evaluate_completion(
        duration=duration,
        session_segments=_segments_for_sessions(conn, [session_id]),
        cycle_segments=_segments_for_sessions(conn, cycle),
        reached_eof=bool(s["reached_eof"]),
        end_reason=s["end_reason"],
        threshold=cfg.tracking.completion_threshold,
        min_coverage=cfg.tracking.min_completion_coverage,
    )
    # A rewatch is any viewing that starts after an earlier completion. Decided
    # here as well as at load time, because the earlier completion may have
    # been ingested after this session started (or merged in later).
    rewatch = conn.execute(
        "SELECT 1 FROM completion WHERE media_id=? AND completed_at <= ?"
        " AND (session_id IS NULL OR session_id != ?) UNION ALL"
        " SELECT 1 FROM imported_progress WHERE media_id=? AND completed=1 AND observed_at <= ? LIMIT 1",
        (mid, s["started_at"], session_id, mid, s["started_at"])).fetchone() is not None
    conn.execute(
        "UPDATE playback_session SET completed=?, completion_basis=?, completion_note=?, is_rewatch=?,"
        " updated_at=? WHERE id=?",
        (int(res.completed), res.basis, res.note, int(rewatch), now_ms(), session_id))
    if res.completed:
        conn.execute(
            "INSERT OR IGNORE INTO completion(media_id, session_id, completed_at, basis, coverage_ratio, source)"
            " VALUES (?,?,?,?,?, 'tracker')",
            (mid, session_id, s["ended_at"] or s["last_position_at"] or s["started_at"],
             res.basis, res.coverage_ratio))
    else:
        conn.execute("DELETE FROM completion WHERE session_id=?", (session_id,))


def recompute(conn, media_id: int, cfg: Config) -> None:
    sessions = conn.execute(
        "SELECT * FROM playback_session WHERE media_id=? AND state != 'failed'", (media_id,)).fetchall()
    media = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if media is None:
        return

    duration = media["duration"]
    latest_dur_at = -1
    for s in sessions:
        if valid_duration(s["duration"]) and (s["last_position_at"] or 0) > latest_dur_at:
            duration, latest_dur_at = s["duration"], s["last_position_at"] or 0
    if valid_duration(duration) and (not media["duration"] or abs(media["duration"] - duration) > 1):
        conn.execute("UPDATE media SET duration=?, updated_at=? WHERE id=?", (duration, now_ms(), media_id))

    segs = _segments_for_sessions(conn, [s["id"] for s in sessions])
    merged = merge_intervals(segs)
    if valid_duration(duration):
        merged = clip_intervals(merged, duration)

    best = None  # (at, position, source, session_id, completed)
    min_s = cfg.tracking.min_resume_session_seconds
    for s in sessions:
        if s["last_position"] is None or s["last_position_at"] is None:
            continue
        meaningful = (s["active_seconds"] or 0) >= min_s or (s["seek_count"] or 0) > 0 or s["completed"]
        if not meaningful:
            continue
        cand = (s["last_position_at"], s["last_position"], "session", s["id"], bool(s["completed"]))
        if best is None or cand[0] > best[0]:
            best = cand
    imp = conn.execute(
        "SELECT * FROM imported_progress WHERE media_id=? ORDER BY observed_at DESC LIMIT 1",
        (media_id,)).fetchone()
    if imp is not None and imp["position"] is not None and (best is None or imp["observed_at"] > best[0]):
        best = (imp["observed_at"], imp["position"], f"import:{imp['source']}", None, bool(imp["completed"]))
    # "Mark as completed" newer than any playback: the title is finished even if the player never
    # saw its last seconds. The last real position is kept; viewing it again starts a rewatch.
    manual = conn.execute("SELECT MAX(completed_at) FROM completion WHERE media_id=? AND source='user'",
                          (media_id,)).fetchone()[0]
    if manual is not None and (best is None or manual >= best[0]):
        best = (manual, best[1] if best else None, "manual", None, True)

    comp = conn.execute(
        "SELECT COUNT(*), MIN(completed_at), MAX(completed_at) FROM completion WHERE media_id=?",
        (media_id,)).fetchone()
    imported_done = conn.execute(
        "SELECT MIN(observed_at), MAX(observed_at) FROM imported_progress WHERE media_id=? AND completed=1",
        (media_id,)).fetchone()
    count = comp[0] or 0
    first_done = comp[1] if comp[1] is not None else imported_done[0]
    last_done = comp[2] if comp[2] is not None else imported_done[1]
    watched = count > 0 or imported_done[0] is not None

    last_watched = None
    for s in sessions:
        t = s["ended_at"] or s["last_position_at"] or s["started_at"]
        if t and (last_watched is None or t > last_watched):
            last_watched = t
    if imp is not None and (last_watched is None or imp["observed_at"] > last_watched):
        last_watched = imp["observed_at"]
    if manual is not None and (last_watched is None or manual > last_watched):
        last_watched = manual

    conn.execute(
        "INSERT INTO media_progress(media_id, resume_position, resume_at, resume_source, resume_session_id,"
        " duration, latest_completed, watched, completion_count, first_completed_at, last_completed_at,"
        " coverage_seconds, coverage_json, total_active_seconds, total_media_seconds, session_count,"
        " last_watched_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(media_id) DO UPDATE SET resume_position=excluded.resume_position,"
        " resume_at=excluded.resume_at, resume_source=excluded.resume_source,"
        " resume_session_id=excluded.resume_session_id, duration=excluded.duration,"
        " latest_completed=excluded.latest_completed, watched=excluded.watched,"
        " completion_count=excluded.completion_count, first_completed_at=excluded.first_completed_at,"
        " last_completed_at=excluded.last_completed_at, coverage_seconds=excluded.coverage_seconds,"
        " coverage_json=excluded.coverage_json, total_active_seconds=excluded.total_active_seconds,"
        " total_media_seconds=excluded.total_media_seconds, session_count=excluded.session_count,"
        " last_watched_at=excluded.last_watched_at, updated_at=excluded.updated_at",
        (media_id,
         best[1] if best else None, best[0] if best else None, best[2] if best else None,
         best[3] if best else None, duration,
         int(best[4]) if best else 0, int(watched), count, first_done, last_done,
         covered_seconds(merged), json.dumps([[round(a, 2), round(b, 2)] for a, b in merged]),
         sum(s["active_seconds"] or 0 for s in sessions),
         sum(s["media_seconds"] or 0 for s in sessions),
         len(sessions), last_watched, now_ms()))

    # Keep the parent (series) summary fresh for listings.
    if media["parent_id"]:
        _recompute_parent(conn, media["parent_id"])


def _recompute_parent(conn, parent_id: int) -> None:
    row = conn.execute(
        "SELECT MAX(mp.last_watched_at), SUM(mp.total_active_seconds), SUM(mp.total_media_seconds),"
        " SUM(mp.session_count) FROM media_progress mp JOIN media m ON m.id=mp.media_id"
        " WHERE m.parent_id=?", (parent_id,)).fetchone()
    conn.execute(
        "INSERT INTO media_progress(media_id, total_active_seconds, total_media_seconds, session_count,"
        " last_watched_at, updated_at) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(media_id) DO UPDATE SET total_active_seconds=excluded.total_active_seconds,"
        " total_media_seconds=excluded.total_media_seconds, session_count=excluded.session_count,"
        " last_watched_at=excluded.last_watched_at, updated_at=excluded.updated_at",
        (parent_id, row[1] or 0, row[2] or 0, row[3] or 0, row[0], now_ms()))


def rebuild_all(conn, cfg: Config) -> int:
    """Re-evaluate every finished session and regenerate media_progress."""
    n = 0
    for (sid,) in conn.execute(
            "SELECT id FROM playback_session WHERE state IN ('ended','crashed') ORDER BY started_at").fetchall():
        finalize_session(conn, sid, cfg)
    conn.execute("DELETE FROM media_progress")
    for (mid,) in conn.execute(
            "SELECT DISTINCT media_id FROM playback_session WHERE media_id IS NOT NULL"
            " UNION SELECT DISTINCT media_id FROM imported_progress"
            " UNION SELECT DISTINCT media_id FROM completion WHERE source='user'").fetchall():
        recompute(conn, mid, cfg)
        n += 1
    return n
