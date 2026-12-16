"""Spool ingestion: the single coordinated writer of playback history.

Each mpv instance appends JSON lines to data\\spool\\<instance>.jsonl. This
module reads the complete lines past the last committed offset and applies
them, together with the new offset, in ONE transaction. Consequences:

  * a crash of the ingester at any point loses nothing - the uncommitted
    lines are simply read again;
  * events are applied at most once - each carries (instance, seq), and an
    instance's last applied seq is committed with its effects, so re-reading
    (two ingesters, a restored backup, a reset offset) skips duplicates;
  * a malformed line is recorded in ingest_error rather than dropped silently;
  * a partial last line (player killed mid-write) is never parsed as data.

When a player process is gone without having written its shutdown events, its
open sessions are closed as "crashed" at their last durable checkpoint; no
viewing activity is invented after it.
"""

from __future__ import annotations

import json
import logging
import ntpath
import os
import re
import time
from collections import deque
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import identity as ident_mod
from . import progress
from . import works as works_mod
from .config import Config
from .db import now_ms, transaction
from .paths import Paths
from .sanitize import locator_kind, redact_text, sanitize_url
from .winproc import mpv_instance_alive, native_instance_alive

log = logging.getLogger("watchtracker.ingest")

DISCRETE_EVENTS = {"pause", "unpause", "stall", "unstall", "speed", "seek", "eofr",
                   "play", "load", "start", "end", "meta", "title"}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _short(v, n):
    return v[:n] if isinstance(v, str) and v else None


def _safe_title(title, kind):
    """mpv names network media after the URL, query string included; that is
    where signed tokens live, so it never reaches the database."""
    if not isinstance(title, str) or not title:
        return None
    if kind == "url":
        title = re.split(r"[?#]", title, maxsplit=1)[0]
    return redact_text(title)[:1000]


class Ingestor:
    def __init__(self, conn, paths: Paths, cfg: Config, *, alive=mpv_instance_alive,
                 crash_grace_ms: int = 3000):
        self.conn = conn
        self.paths = paths
        self.cfg = cfg
        self.alive = alive
        # A tracker inside another program (tvtracker: the website's YouTube frame) is not an mpv process.
        self.alive_native = native_instance_alive if alive is mpv_instance_alive else alive
        self.crash_grace_ms = crash_grace_ms
        self._pending_latency: list[tuple[str, float]] = []
        self.latencies = deque(maxlen=5000)       # recent sample->commit delays (ms)
        self.latency_samples = deque(maxlen=5000)  # (seconds into the player instance, delay ms)
        self.commit_durations = deque(maxlen=5000)
        self.events_applied = 0
        self.duplicates_skipped = 0
        self.errors = 0

    # ------------------------------------------------------------------ api
    def run_once(self) -> int:
        """Ingest everything available; returns the number of events applied."""
        applied = 0
        spool = self.paths.spool
        if spool.exists():
            for entry in sorted(os.scandir(spool), key=lambda e: e.name):
                if entry.is_file() and entry.name.endswith(".jsonl"):
                    applied += self._ingest_file(Path(entry.path))
        self._finalize_dead_instances()
        self._close_ghost_sessions()
        self._archive_finished()
        if self._pending_latency:
            with transaction(self.conn):
                self._flush_latency()
        return applied

    def active_instances(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM player_instance WHERE status='active'").fetchone()[0]

    # ------------------------------------------------------------- reading
    def _ingest_file(self, path: Path) -> int:
        name = path.name
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return 0
        row = self.conn.execute("SELECT * FROM spool_file WHERE name=?", (name,)).fetchone()
        offset = row["offset"] if row else 0
        if size < offset:
            self._record_error(name, offset, "spool file is shorter than the committed offset", None)
            return 0
        if size == offset and row is not None:
            return 0
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(size - offset)
        nl = data.rfind(b"\n")
        if nl < 0:
            if row is None:
                with transaction(self.conn):
                    self._register_spool(name, 0, size)
            return 0
        chunk = data[: nl + 1]
        events, bad = [], []
        pos = offset
        for raw in chunk.split(b"\n")[:-1]:
            line_off = pos
            pos += len(raw) + 1
            raw = raw.rstrip(b"\r")
            if not raw.strip():
                continue
            try:
                ev = json.loads(raw.decode("utf-8"))
                if not isinstance(ev, dict) or "iid" not in ev or not isinstance(ev.get("seq"), int):
                    raise ValueError("missing iid/seq")
                events.append(ev)
            except (ValueError, UnicodeDecodeError) as e:
                bad.append((line_off, str(e), raw[:2000].decode("utf-8", "replace")))

        t0 = time.perf_counter()
        cp_samples = []
        with transaction(self.conn):
            if row is None:
                self._register_spool(name, 0, size)
            touched: set[int] = set()
            applied = 0
            for ev in events:
                if self._apply(ev, name, touched):
                    applied += 1
                    if ev.get("t") == "cp" and ev.get("wa") and _num(ev.get("w")):
                        started = self._instance_start(ev["iid"])
                        cp_samples.append((ev.get("sid"), ev["w"], (ev["w"] - started) / 1000 if started else None))
            for line_off, err, text in bad:
                self._record_error(name, line_off, err, text)
            iid = events[0]["iid"] if events else None
            self.conn.execute(
                "UPDATE spool_file SET offset=MAX(offset, ?), size_seen=?, updated_at=?,"
                " instance_id=COALESCE(instance_id, ?) WHERE name=?",
                (offset + len(chunk), size, now_ms(), iid, name))
            self._flush_latency()
            for mid in touched:
                progress.recompute(self.conn, mid, self.cfg)
            works_mod.sync(self.conn, touched)         # new / refined titles get their canonical work
        committed = time.time() * 1000.0
        self.commit_durations.append((time.perf_counter() - t0) * 1000.0)
        for sid, w, age in cp_samples:
            lat = committed - w
            self.latencies.append(lat)
            if age is not None:
                self.latency_samples.append((age, lat))
            self._pending_latency.append((sid, lat))
        self.events_applied += applied
        return applied

    def _instance_start(self, iid):
        row = self.conn.execute("SELECT started_at FROM player_instance WHERE id=?", (iid,)).fetchone()
        return row[0] if row else None

    def _register_spool(self, name, offset, size):
        now = now_ms()
        self.conn.execute(
            "INSERT OR IGNORE INTO spool_file(name, offset, size_seen, status, first_seen, updated_at)"
            " VALUES (?,?,?,'open',?,?)", (name, offset, size, now, now))

    def _record_error(self, name, offset, err, text):
        self.errors += 1
        self.conn.execute(
            "INSERT OR IGNORE INTO ingest_error(spool_name, offset, error, line, created_at)"
            " VALUES (?,?,?,?,?)", (name, offset, err, text, now_ms()))

    def _flush_latency(self):
        for sid, lat in self._pending_latency:
            self.conn.execute(
                "UPDATE playback_session SET cp_latency_sum_ms=cp_latency_sum_ms+?,"
                " cp_latency_n=cp_latency_n+1,"
                " cp_latency_max_ms=MAX(COALESCE(cp_latency_max_ms, 0), ?) WHERE id=?",
                (lat, lat, sid))
        self._pending_latency.clear()

    # ------------------------------------------------------------ applying
    def _apply(self, ev: dict, spool_name: str, touched: set) -> bool:
        iid, seq, kind = ev["iid"], ev["seq"], ev.get("t")
        w = _num(ev.get("w")) or now_ms()
        inst = self.conn.execute(
            "SELECT last_seq FROM player_instance WHERE id=?", (iid,)).fetchone()
        if inst is None:
            self.conn.execute(
                "INSERT INTO player_instance(id, spool_file, started_at, last_event_at, last_seq)"
                " VALUES (?,?,?,?,0)", (iid, spool_name, w, w))
        elif seq <= inst["last_seq"]:
            self.duplicates_skipped += 1
            return False
        handler = getattr(self, f"_ev_{kind}", None)
        if handler is not None:
            handler(ev, w, touched)
        else:
            self._event_row(ev, w, None)   # forward compatible: keep unknown kinds
        self.conn.execute(
            "UPDATE player_instance SET last_seq=?, last_event_at=MAX(COALESCE(last_event_at,0), ?)"
            " WHERE id=?", (seq, w, iid))
        return True

    def _event_row(self, ev, w, position, data=None):
        payload = data if data is not None else {
            k: v for k, v in ev.items() if k not in ("fmt", "t", "seq", "iid", "w", "wa", "sid")}
        self.conn.execute(
            "INSERT OR IGNORE INTO session_event(instance_id, seq, session_id, kind, at, position, data_json)"
            " VALUES (?,?,?,?,?,?,?)",
            (ev["iid"], ev["seq"], ev.get("sid"), ev.get("t"), w, position,
             json.dumps(payload, ensure_ascii=False) if payload else None))

    def _session(self, sid):
        return self.conn.execute("SELECT * FROM playback_session WHERE id=?", (sid,)).fetchone()

    def _ensure_session(self, ev, w):
        s = self._session(ev.get("sid"))
        if s is None:
            # The start line is missing (should not happen); keep the data anyway.
            now = now_ms()
            self.conn.execute(
                "INSERT INTO playback_session(id, instance_id, source_app, started_at, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?)", (ev["sid"], ev["iid"], "mpv", w, now, now))
            s = self._session(ev["sid"])
        return s

    # instance lifecycle -------------------------------------------------
    def _ev_instance(self, ev, w, touched):
        self.conn.execute(
            "UPDATE player_instance SET pid=?, mpv_version=?, source_app=?, launcher=?,"
            " started_at=MIN(COALESCE(started_at, ?), ?), checkpoint_interval=?, owner=? WHERE id=?",
            (ev.get("pid"), ev.get("mpv"), ev.get("src"), ev.get("launcher"), w, w,
             _num(ev.get("interval")), _short(ev.get("owner"), 40), ev["iid"]))

    def _ev_ipc(self, ev, w, touched):
        path = _short(ev.get("path"), 200)
        if path and path.lower().startswith("\\\\.\\pipe\\"):
            self.conn.execute("UPDATE player_instance SET ipc_path=? WHERE id=?", (path, ev["iid"]))

    def _ev_bye(self, ev, w, touched):
        for s in self.conn.execute(
                "SELECT id FROM playback_session WHERE instance_id=? AND state='active'",
                (ev["iid"],)).fetchall():
            self._close_session(s["id"], w, "quit", touched, cause="closed")
        self.conn.execute(
            "UPDATE player_instance SET status='closed', ended_at=? WHERE id=?", (w, ev["iid"]))

    # session lifecycle --------------------------------------------------
    def _ev_start(self, ev, w, touched):
        raw = ev.get("path")
        kind = locator_kind(raw)
        stored = raw
        if kind == "file" and raw:
            stored = _absolute_path(raw, ev.get("wd"))
        elif kind == "url" and raw:
            stored = sanitize_url(raw)[0]
        ident = ev.get("ident") if isinstance(ev.get("ident"), dict) else None
        if ident and kind == "url" and stored:
            # The app supplied the identity; the stream URL is short-lived and
            # its path is often a signed token. Keep only where it came from.
            parts = urlsplit(stored)
            stored = f"{parts.scheme}://{parts.netloc}/"
        if ident is None and ev.get("ident_raw"):
            ident_mod.flag(self.conn, "bad-identity",
                           "a launcher passed watchtracker-identity that could not be decoded",
                           session_id=ev.get("sid"))
        now = now_ms()
        self.conn.execute(
            "INSERT OR IGNORE INTO playback_session(id, instance_id, source_app, launcher, locator_kind,"
            " locator, identity_json, started_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ev["sid"], ev["iid"], ev.get("src") or "mpv", ev.get("launcher"), kind, stored,
             ident_mod.identity_json(ident), w, now, now))
        self._event_row(ev, w, None, {
            "stripped": bool(ev.get("stripped")), "playlist_pos": ev.get("playlist_pos"),
            "playlist_count": ev.get("playlist_count")})

    def _ev_load(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        start = self.conn.execute(
            "SELECT data_json FROM session_event WHERE session_id=? AND kind='start'", (s["id"],)).fetchone()
        stripped = bool(json.loads(start[0]).get("stripped")) if start and start[0] else False
        ident = json.loads(s["identity_json"]) if s["identity_json"] else None
        dur = _num(ev.get("dur"))
        title = _safe_title(ev.get("title"), s["locator_kind"])
        tags = ev.get("tags") if isinstance(ev.get("tags"), dict) else {}
        media_id, how = ident_mod.resolve_session(
            self.conn, identity=ident, locator=s["locator"],
            locator_abs=s["locator"] if s["locator_kind"] == "file" else None,
            stripped=stripped, size=_num(ev.get("size")), duration=dur, media_title=title,
            tags=tags, session_id=s["id"])
        rewatch = 0
        if media_id is not None:
            done = self.conn.execute(
                "SELECT 1 FROM completion WHERE media_id=? AND completed_at < ? UNION ALL"
                " SELECT 1 FROM imported_progress WHERE media_id=? AND completed=1 AND observed_at < ?"
                " LIMIT 1", (media_id, s["started_at"], media_id, s["started_at"])).fetchone()
            rewatch = 1 if done else 0
            touched.add(media_id)
        self.conn.execute(
            "UPDATE playback_session SET media_id=?, original_media_id=COALESCE(original_media_id, ?),"
            " duration=COALESCE(?, duration), raw_title=?, is_rewatch=?, updated_at=? WHERE id=?",
            (media_id, media_id, dur, title, rewatch, now_ms(), s["id"]))
        self._event_row(ev, w, None, {"resolved_by": how, "size": ev.get("size"),
                                      "format": ev.get("fmt_name"), "net": ev.get("net"),
                                      "seekable": ev.get("seekable"), "tags": tags})

    def _ev_meta(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        ident = json.loads(s["identity_json"]) if s["identity_json"] else {}
        for k in ("title", "stype", "release_year"):
            if ev.get(k) not in (None, ""):
                ident[k] = ev[k]
        ident.setdefault("src", ev.get("src"))
        self.conn.execute("UPDATE playback_session SET identity_json=?, updated_at=? WHERE id=?",
                          (ident_mod.identity_json(ident), now_ms(), s["id"]))
        if s["media_id"] is not None and ident.get("src") == "moviebox" and ident.get("subject_id"):
            mid = ident_mod.resolve_moviebox(self.conn, ident, duration=s["duration"])
            touched.add(mid)
        self._event_row(ev, w, None)

    def _ev_title(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        title = _safe_title(ev.get("title"), s["locator_kind"])
        self.conn.execute("UPDATE playback_session SET raw_title=?, updated_at=? WHERE id=?",
                          (title, now_ms(), s["id"]))
        if s["media_id"] is not None and title:
            m = self.conn.execute("SELECT title_source, provisional FROM media WHERE id=?",
                                  (s["media_id"],)).fetchone()
            if m and m["title_source"] == "media-title" and m["provisional"]:
                from .parse import normalize_title
                self.conn.execute("UPDATE media SET title=?, title_norm=?, updated_at=? WHERE id=?",
                                  (title, normalize_title(title), now_ms(), s["media_id"]))
            ident_mod.add_alias(self.conn, s["media_id"], title, "media-title")

    def _ev_play(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        pos = _num(ev.get("pos"))
        self.conn.execute(
            "UPDATE playback_session SET first_play_at=COALESCE(first_play_at, ?),"
            " start_position=COALESCE(start_position, ?), updated_at=? WHERE id=?",
            (w, pos, now_ms(), s["id"]))
        self._event_row(ev, w, pos)

    def _ev_cp(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        pos = _num(ev.get("pos"))
        paused = 1 if ev.get("p") or ev.get("pfc") else 0
        prev_playing = s["last_cp_wall"] is not None and not s["paused"]
        gap = (w - s["last_cp_wall"]) if (prev_playing and not paused) else None
        self.conn.execute(
            "UPDATE playback_session SET"
            " last_position=COALESCE(?, last_position),"
            " last_position_at=CASE WHEN ? IS NOT NULL THEN ? ELSE last_position_at END,"
            " start_position=COALESCE(start_position, ?),"
            " duration=COALESCE(?, duration), speed=COALESCE(?, speed), paused=?,"
            " active_seconds=MAX(active_seconds, COALESCE(?, 0)),"
            " media_seconds=MAX(media_seconds, COALESCE(?, 0)),"
            " cp_count=cp_count+1,"
            " cp_gap_max_ms=CASE WHEN ? IS NULL THEN cp_gap_max_ms"
            "   ELSE MAX(COALESCE(cp_gap_max_ms, 0), ?) END,"
            " last_cp_wall=?, updated_at=? WHERE id=?",
            (pos, pos, w, pos, _num(ev.get("dur")), _num(ev.get("spd")), paused,
             _num(ev.get("act")), _num(ev.get("med")), gap, gap, w, now_ms(), s["id"]))
        top = None
        for seg in ev.get("sg") or []:
            if not (isinstance(seg, list) and len(seg) == 3):
                continue
            idx, a, b = seg
            if _num(a) is None or _num(b) is None or not isinstance(idx, int):
                continue
            self.conn.execute(
                "INSERT INTO session_segment(session_id, seg_index, start_pos, end_pos) VALUES (?,?,?,?)"
                " ON CONFLICT(session_id, seg_index) DO UPDATE SET"
                " start_pos=MIN(start_pos, excluded.start_pos), end_pos=MAX(end_pos, excluded.end_pos)",
                (s["id"], idx, min(a, b), max(a, b)))
            top = max(top or 0, a, b)
        if top is not None:
            self.conn.execute(
                "UPDATE playback_session SET max_natural_position=MAX(COALESCE(max_natural_position, 0), ?)"
                " WHERE id=?", (top, s["id"]))
        if s["media_id"] is not None:
            touched.add(s["media_id"])

    def _ev_pause(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        self.conn.execute("UPDATE playback_session SET pause_count=pause_count+1 WHERE id=?", (s["id"],))
        self._event_row(ev, w, _num(ev.get("pos")))

    def _ev_unpause(self, ev, w, touched):
        self._ensure_session(ev, w)
        self._event_row(ev, w, _num(ev.get("pos")))

    _ev_stall = _ev_unpause
    _ev_unstall = _ev_unpause

    def _ev_speed(self, ev, w, touched):
        self._ensure_session(ev, w)
        self._event_row(ev, w, _num(ev.get("pos")))

    def _ev_seek(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        self.conn.execute("UPDATE playback_session SET seek_count=seek_count+1 WHERE id=?", (s["id"],))
        self._event_row(ev, w, _num(ev.get("to")))

    def _ev_eofr(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        self.conn.execute("UPDATE playback_session SET reached_eof=1 WHERE id=?", (s["id"],))
        self._event_row(ev, w, _num(ev.get("pos")))

    def _ev_end(self, ev, w, touched):
        s = self._ensure_session(ev, w)
        reason = ev.get("reason") or "unknown"
        pos = _num(ev.get("pos"))
        if pos is not None:
            self.conn.execute(
                "UPDATE playback_session SET last_position=?,"
                " last_position_at=MAX(COALESCE(last_position_at, 0), ?) WHERE id=? AND state='active'",
                (pos, s["last_cp_wall"] or w, s["id"]))
        self._event_row(ev, w, pos)
        cause = ev.get("cause")
        if cause not in ("natural", "next", "seek_end", "closed", "error", "crash"):
            cause = None      # an older script, or something unexpected: unknown, not guessed
        self._close_session(s["id"], w, reason, touched, loaded=ev.get("loaded"), cause=cause)

    def _close_session(self, sid, w, reason, touched, *, loaded=None, crashed=False, cause=None):
        s = self._session(sid)
        if s is None or s["state"] != "active":
            return
        played = bool(s["first_play_at"] or s["cp_count"])
        if crashed:
            state = "crashed" if played else "failed"
        else:
            state = "ended" if (played or loaded) and s["media_id"] is not None else "failed"
        self.conn.execute(
            "UPDATE playback_session SET state=?, end_reason=?, ended_at=?,"
            " reached_eof=MAX(reached_eof, ?), end_cause=COALESCE(?, end_cause), updated_at=? WHERE id=?",
            (state, reason, w, 1 if reason == "eof" else 0, "crash" if crashed else cause, now_ms(), sid))
        if state in ("ended", "crashed"):
            progress.finalize_session(self.conn, sid, self.cfg)
        if s["media_id"] is not None:
            touched.add(s["media_id"])

    # ---------------------------------------------------- crash recovery
    GHOST_QUIET_MS = 120_000

    def _close_ghost_sessions(self) -> None:
        """Phone / TV: the player is this very process, so `_finalize_dead_instances` never finds it dead. A
        session that this process's tracker no longer has open, and that nothing was heard of for two
        minutes, lost its `end` (the screen went away with it): close it at its last checkpoint."""
        from . import tvtracker
        live = tvtracker.live_session_ids()
        if live is None:
            return                                  # no native player in this process (the desktop daemon)
        cutoff = now_ms() - self.GHOST_QUIET_MS
        rows = self.conn.execute(
            "SELECT s.*, sf.offset AS sf_offset, sf.name AS sf_name FROM playback_session s"
            " JOIN player_instance pi ON pi.id = s.instance_id"
            " LEFT JOIN spool_file sf ON sf.instance_id = pi.id"
            " WHERE s.state='active' AND pi.pid=?", (os.getpid(),)).fetchall()
        for s in rows:
            if s["id"] in live:
                continue
            last = max(s["last_position_at"] or 0, s["first_play_at"] or 0, s["started_at"] or 0)
            if last > cutoff:
                continue
            path = self.paths.spool / (s["sf_name"] or f"{s['instance_id']}.jsonl")
            if path.exists() and path.stat().st_size > (s["sf_offset"] or 0):
                with open(path, "rb") as fh:
                    fh.seek(s["sf_offset"] or 0)
                    if b"\n" in fh.read():
                        continue                    # its lines are still to be read
            with transaction(self.conn):
                touched: set[int] = set()
                self._close_session(s["id"], last, "crash", touched, crashed=True)
                for mid in touched:
                    progress.recompute(self.conn, mid, self.cfg)
            log.info("session %s: its player screen is gone; closed at its last checkpoint", s["id"])

    def _finalize_dead_instances(self) -> None:
        rows = self.conn.execute(
            "SELECT pi.*, sf.offset AS sf_offset, sf.name AS sf_name FROM player_instance pi"
            " LEFT JOIN spool_file sf ON sf.instance_id = pi.id WHERE pi.status='active'").fetchall()
        for inst in rows:
            if inst["started_at"] and now_ms() - inst["started_at"] < self.crash_grace_ms:
                continue
            native = str(inst["mpv_version"] or "").startswith("tvtracker/")
            if (self.alive_native if native else self.alive)(inst["pid"], inst["started_at"]):
                continue
            name = inst["sf_name"] or f"{inst['id']}.jsonl"
            path = self.paths.spool / name
            trailing = 0
            if path.exists():
                size = path.stat().st_size
                offset = inst["sf_offset"] or 0
                if size > offset:
                    with open(path, "rb") as fh:
                        fh.seek(offset)
                        rest = fh.read()
                    if b"\n" in rest:
                        continue   # complete lines still to ingest first
                    trailing = len(rest)
            with transaction(self.conn):
                touched: set[int] = set()
                if trailing:
                    self._record_error(name, (inst["sf_offset"] or 0), "partial final line from a "
                                       "terminated player (discarded)", None)
                for s in self.conn.execute(
                        "SELECT * FROM playback_session WHERE instance_id=? AND state='active'",
                        (inst["id"],)).fetchall():
                    # The last durable checkpoint is the end; nothing after it is assumed.
                    end_at = s["last_position_at"] or s["first_play_at"] or s["started_at"]
                    self._close_session(s["id"], end_at, "crash", touched, crashed=True)
                self.conn.execute(
                    "UPDATE player_instance SET status='crashed', ended_at=COALESCE(last_event_at, ?)"
                    " WHERE id=?", (now_ms(), inst["id"]))
                self.conn.execute(
                    "UPDATE spool_file SET status='done', offset=offset+?, updated_at=? WHERE name=?",
                    (trailing, now_ms(), name))
                for mid in touched:
                    progress.recompute(self.conn, mid, self.cfg)
            log.info("player instance %s ended without shutdown; recovered from last checkpoint", inst["id"])

    def _archive_finished(self) -> None:
        rows = self.conn.execute(
            "SELECT sf.name, sf.offset, pi.status, pi.last_event_at FROM spool_file sf"
            " LEFT JOIN player_instance pi ON pi.id = sf.instance_id WHERE sf.status != 'archived'").fetchall()
        for r in rows:
            path = self.paths.spool / r["name"]
            if not path.exists():
                continue
            if r["status"] not in ("closed", "crashed"):
                continue
            if path.stat().st_size != r["offset"]:
                continue
            stamp = time.strftime("%Y-%m", time.gmtime((r["last_event_at"] or now_ms()) / 1000))
            dest_dir = self.paths.spool_archive / stamp
            dest_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(path, dest_dir / r["name"])
            except OSError:
                continue   # still held open by an exiting player; try again later
            with transaction(self.conn):
                self.conn.execute("UPDATE spool_file SET status='archived', updated_at=? WHERE name=?",
                                  (now_ms(), r["name"]))

    def prune_archive(self) -> int:
        days = self.cfg.ingest.spool_retention_days
        if days <= 0 or not self.paths.spool_archive.exists():
            return 0
        cutoff = time.time() - days * 86400
        removed = 0
        for p in self.paths.spool_archive.rglob("*.jsonl"):
            if p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        return removed


def _absolute_path(raw: str, wd: str | None) -> str:
    if raw.lower().startswith("file://"):
        parts = urlsplit(raw)
        p = unquote(parts.path)
        if parts.netloc:
            p = f"\\\\{parts.netloc}{p.replace('/', chr(92))}"
        elif len(p) > 2 and p[0] == "/" and p[2] == ":":
            p = p[1:]
        raw = p
    if not ntpath.isabs(raw) and wd:
        raw = ntpath.join(wd, raw)
    return ntpath.normpath(raw)
