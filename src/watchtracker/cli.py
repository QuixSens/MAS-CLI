"""Command-line interface: `.\\watch.ps1 <command>` (or `python src\\watchtracker_main.py`)."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

from . import __version__
from . import actions
from . import backup as backup_mod
from . import daemon
from . import doctor as doctor_mod
from . import launch
from . import library as lib
from .adapters import anime_sh as anime_adapter
from .adapters import moviebox as moviebox_adapter
from .config import ConfigError, load_config, write_default
from .db import open_db, transaction
from .identity import display_label
from .ingest import Ingestor
from .model import fmt_clock, fmt_duration
from .paths import Paths
from .sanitize import redact_text


# ---------------------------------------------------------------------------
# output helpers

def _out(text: str = "") -> None:
    print(text)


def _table(rows: list[list], headers: list[str]) -> None:
    if not rows:
        _out("(nothing to show)")
        return
    rows = [["" if c is None else str(c) for c in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    _out("  ".join(h.ljust(w) for h, w in zip(headers, widths)).rstrip())
    _out("  ".join("-" * w for w in widths))
    for r in rows:
        _out("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())


def _trunc(s, n=48):
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def _pct(a, b):
    if not a or not b:
        return "-"
    return f"{min(100, 100 * a / b):.0f}%"


class Ctx:
    def __init__(self, args):
        self.args = args
        self.paths = Paths.default()
        self.paths.ensure()
        self.cfg = load_config(self.paths.config_file)
        self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = open_db(self.paths.db)
        return self._conn

    def fresh(self) -> None:
        """Bring the database up to date when no background ingester is running."""
        if not daemon.status(self.paths)["running"]:
            Ingestor(self.conn, self.paths, self.cfg).run_once()

    def close(self):
        if self._conn is not None:
            self._conn.close()


# ---------------------------------------------------------------------------
# commands

def cmd_init(ctx: Ctx) -> int:
    created = write_default(ctx.paths.config_file)
    ctx.conn  # creates + migrates
    changed = moviebox_adapter.seed_config(ctx.paths)
    (anime_adapter.home(ctx.paths) / "config").mkdir(parents=True, exist_ok=True)
    _out(f"database:  {ctx.paths.db}")
    _out(f"config:    {ctx.paths.config_file}{' (created)' if created else ''}")
    _out(f"MovieBox:  {moviebox_adapter.config_dir(ctx.paths)}{' (seeded ' + ', '.join(changed) + ')' if changed else ''}")
    _out(f"anime-sh:  {anime_adapter.home(ctx.paths)}")
    return 0


def cmd_status(ctx: Ctx) -> int:
    ctx.fresh()
    st = daemon.status(ctx.paths)
    conn = ctx.conn
    active = conn.execute(
        "SELECT s.*, pi.pid FROM playback_session s JOIN player_instance pi ON pi.id = s.instance_id"
        " WHERE s.state='active' AND pi.status='active' ORDER BY s.started_at").fetchall()
    pending = 0
    offs = dict(conn.execute("SELECT name, offset FROM spool_file").fetchall())
    for f in ctx.paths.spool.glob("*.jsonl"):
        pending += max(0, f.stat().st_size - offs.get(f.name, 0))
    counts = conn.execute(
        "SELECT (SELECT COUNT(*) FROM media WHERE merged_into IS NULL AND kind!='series'),"
        " (SELECT COUNT(*) FROM playback_session WHERE state!='failed'),"
        " (SELECT COUNT(*) FROM completion)").fetchone()
    data = {
        "tracker": st,
        "active_playback": [{
            "session": s["id"], "pid": s["pid"], "source": s["source_app"],
            "title": display_label(conn, s["media_id"]) if s["media_id"] else s["raw_title"],
            "position": s["last_position"], "duration": s["duration"], "paused": bool(s["paused"]),
            "speed": s["speed"], "viewing_seconds": s["active_seconds"],
            "last_checkpoint_age_s": (time.time() * 1000 - s["last_position_at"]) / 1000 if s["last_position_at"] else None,
        } for s in active],
        "queued_bytes": pending,
        "database": str(ctx.paths.db), "titles": counts[0], "sessions": counts[1], "completions": counts[2],
    }
    if ctx.args.json:
        _out(lib.to_json(data))
        return 0
    if st["running"]:
        hb = st["heartbeat_age_s"]
        _out(f"Tracker:  running (pid {st['pid']}){f', heartbeat {hb:.0f}s ago' if hb is not None else ''}")
    else:
        _out("Tracker:  not running - events queue in data\\spool and are ingested on the next start/command")
    _out(f"Database: {ctx.paths.db}  ({counts[0]} titles, {counts[1]} sessions, {counts[2]} completions)")
    _out(f"Queue:    {pending} byte(s) waiting")
    _out("")
    if not active:
        _out("Nothing is playing.")
    for a in data["active_playback"]:
        state = "paused" if a["paused"] else f"playing x{a['speed'] or 1:g}"
        _out(f"> {a['title']}  [{a['source']}, pid {a['pid']}]")
        _out(f"  {fmt_clock(a['position'])} / {fmt_clock(a['duration'])}  {state}, "
             f"watched {fmt_duration(a['viewing_seconds'])} this session"
             + (f", last checkpoint {a['last_checkpoint_age_s']:.1f}s ago" if a["last_checkpoint_age_s"] is not None else ""))
    return 0


def _status_word(r) -> str:
    if r.get("latest_completed"):
        n = r.get("completion_count") or 0
        return "watched" + (f" x{n}" if n > 1 else "")
    if r.get("watched"):
        return "rewatching" if (r.get("resume_position") or 0) > 0 else "watched"
    if (r.get("resume_position") or 0) > 0:
        return "in progress"
    return "-"


def cmd_history(ctx: Ctx) -> int:
    ctx.fresh()
    a = ctx.args
    if a.action == "remove":
        return cmd_history_remove(ctx)
    if a.sessions:
        rows = lib.sessions(ctx.conn, type_=a.type, limit=a.limit)
        if a.json:
            _out(lib.to_json(rows))
            return 0
        _table([[r["media_id"] or "-", _trunc(r["label"]), lib.fmt_time(r["started_at"]), r["source_app"],
                 f"{fmt_clock(r['start_position'])}->{fmt_clock(r['last_position'])}",
                 fmt_duration(r["active_seconds"]), r["end_reason"] or r["state"],
                 "yes" if r["completed"] else "", "rewatch" if r["is_rewatch"] else ""]
                for r in rows],
               ["ID", "Title", "Started", "Source", "Positions", "Viewed", "End", "Done", ""])
        return 0
    rows = lib.history(ctx.conn, ctx.cfg, incomplete=a.incomplete, type_=a.type, limit=a.limit)
    if a.json:
        _out(lib.to_json(rows))
        return 0
    _table([[r["id"], _trunc(r["label"]), r["category"], lib.fmt_time(r["last_watched_at"]),
             f"{fmt_clock(r['resume_position'])} / {fmt_clock(r['duration'])}",
             _pct(r["coverage_seconds"], r["duration"]), fmt_duration(r["total_active_seconds"]),
             _status_word(r), r["source_app"]] for r in rows],
           ["ID", "Title", "Type", "Last watched", "Position", "Seen", "Viewed", "Status", "Source"])
    return 0


def cmd_history_remove(ctx: Ctx) -> int:
    from . import forget as forget_mod
    a = ctx.args
    if a.media_id is None:
        _out("Usage: .\\watch.ps1 history remove <ID>   (IDs are in the first column of `history`)")
        return 2
    conn = ctx.conn
    m = conn.execute("SELECT * FROM media WHERE id=?", (a.media_id,)).fetchone()
    if m is None:
        _out(f"No media with id {a.media_id}")
        return 1
    whole = not a.episode_only
    root, ids = lib._family(conn, a.media_id, whole_show=whole)
    q = ",".join("?" * len(ids))
    n = conn.execute(f"SELECT COUNT(*) FROM playback_session WHERE media_id IN ({q})", ids).fetchone()[0]
    what = display_label(conn, root["id"]) + ("" if not whole or len(ids) == 1 else f" (all {len(ids) - 1} episode records)")
    _out(f"Remove from watch history: {what} - {n} viewing session(s).")
    if not a.yes:
        reply = input("A backup is made first (undo with `watch restore`). Continue? [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            _out("Cancelled.")
            return 1
    r = forget_mod.forget(ctx.paths, conn, ctx.cfg, a.media_id, whole_show=whole, apps=not a.keep_app)
    _out(f"Removed {r['sessions']} session(s), {r['completions']} completion(s), {r['imported']} imported record(s).")
    _out(f"Backup: {r['backup']}")
    for app in ("anime-sh", "moviebox"):
        if app in r:
            _out(f"{app}: {r[app]}")
    return 0


def cmd_resume(ctx: Ctx) -> int:
    ctx.fresh()
    a = ctx.args
    if a.media_id is None:
        rows = lib.resumable(ctx.conn, ctx.cfg, limit=a.limit)
        if a.json:
            _out(lib.to_json(rows))
            return 0
        _table([[r["id"], _trunc(r["label"], 56), fmt_clock(r["resume_target"]), fmt_clock(r["duration"]),
                 _pct(r["resume_target"], r["duration"]), lib.fmt_time(r["resume_at"])] for r in rows],
               ["ID", "Title", "Resume at", "Length", "", "Last watched"])
        if rows:
            _out("\nResume one with: .\\watch.ps1 resume <ID>")
        return 0
    conn = ctx.conn
    plan = actions.resume_plan(conn, ctx.cfg, a.media_id, from_start=a.from_start)
    if plan is None:
        _out(f"No media with id {a.media_id}")
        return 1
    label, pos = plan.label, plan.position
    if plan.route == "anime-sh":
        _out(f"Opening {label} in anime-sh at {fmt_clock(pos)} (synced progress)...")
        anime_adapter.sync_back(conn, ctx.paths, ctx.cfg)
        args = list(plan.app_args)
        # The plan knows the episode, not the language: resume a dub as a dub.
        if anime_adapter.last_audio(ctx.paths, int(args[1].split(":")[1])) == "dub":
            args.append("--dub")
        return anime_adapter.launch(ctx.paths, args)
    if plan.route == "moviebox":
        moviebox_adapter.sync_back(conn, ctx.paths, ctx.cfg)
        _out(f"{label}: resume position {fmt_clock(pos)}.")
        _out("MovieBox streams use short-lived links, so it is resumed from MovieBox itself:")
        _out("  .\\run-moviebox.ps1   then open it from Continue Watching (the position is synced).")
        return 0
    if plan.route == "drive":
        _out(f"{label}: a file in your Google Drive, resume position {fmt_clock(pos)}.")
        _out("Play it from the website: My Drive (or Continue Watching).")
        return 0
    if plan.route == "unavailable":
        _out(f"{label}: no playable source is available (file moved or the stream link was not replayable).")
        _out(f"Resume position is {fmt_clock(pos)}; play the file with: .\\watch.ps1 play <path> --start {int(pos)}")
        return 1
    _out(f"Resuming {label} at {fmt_clock(pos)}")
    return launch.play(ctx.paths, plan.target, start=pos, detach=a.detach)


def cmd_play(ctx: Ctx) -> int:
    a = ctx.args
    rc = launch.play(ctx.paths, a.target, start=a.start, extra=a.mpv_args, detach=a.detach)
    if a.detach or rc != 0 and rc != 4:
        return rc
    # Report what was just recorded. Ingest here even if the background
    # tracker is running: ingestion is idempotent and safe to run concurrently.
    Ingestor(ctx.conn, ctx.paths, ctx.cfg).run_once()
    target = launch.normalize_target(a.target)
    s = ctx.conn.execute(
        "SELECT * FROM playback_session WHERE locator=? COLLATE NOCASE OR locator=? ORDER BY started_at DESC LIMIT 1",
        (target, target)).fetchone()
    if s is not None and s["media_id"]:
        _out(f"Recorded: {display_label(ctx.conn, s['media_id'])} - stopped at {fmt_clock(s['last_position'])}"
             f" / {fmt_clock(s['duration'])}, watched {fmt_duration(s['active_seconds'])}"
             f"{', completed' if s['completed'] else ''} (media id {s['media_id']})")
        if s["completion_note"]:
            _out(f"Note: {s['completion_note']}")
    return rc


def cmd_watchlist(ctx: Ctx) -> int:
    a = ctx.args
    if a.wl_cmd == "add":
        r = lib.watchlist_add(ctx.conn, " ".join(a.title), media_id=a.media, note=a.note)
        _out(f"Added watchlist entry {r['id']}" + (f" (linked to media {r['media_id']})" if r["media_id"] else ""))
        return 0
    if a.wl_cmd == "remove":
        ok = lib.watchlist_remove(ctx.conn, a.entry_id)
        _out("Removed." if ok else f"No active watchlist entry {a.entry_id}.")
        return 0 if ok else 1
    rows = lib.watchlist_list(ctx.conn, include_removed=a.all)
    if a.json:
        _out(lib.to_json(rows))
        return 0
    _table([[r["id"], _trunc(r["label"], 50), r["media_id"] or "-", lib.fmt_time(r["added_at"]),
             "watched" if r["watched"] else ("in progress" if r["resume_position"] else ""),
             _trunc(r["note"] or "", 30), "removed" if r["removed_at"] else ""] for r in rows],
           ["#", "Title", "Media", "Added", "Status", "Note", ""])
    return 0


def cmd_works(ctx: Ctx) -> int:
    """Films / shows across sources (schema v3 works): list, show, split, link, complete."""
    from . import works as works_mod
    from .db import transaction
    a = ctx.args
    conn = ctx.conn
    if a.works_cmd == "list":
        rows = conn.execute("SELECT * FROM (SELECT w.*, (SELECT COUNT(*) FROM media WHERE media.work_id = w.id AND"
                            f" {works_mod.ELIGIBLE}) AS n FROM work w) WHERE n >= ? ORDER BY title",
                            (2 if a.multi else 1,)).fetchall()
        if a.json:
            _out(lib.to_json([dict(r) for r in rows]))
            return 0
        _table([[r["id"], r["kind"], _trunc(r["title"], 40), r["year"] or "-", r["n"], r["basis"],
                 r["imdb_id"] or "-", "locked" if r["locked"] else ""] for r in rows],
               ["#", "Kind", "Title", "Year", "Sources", "Linked by", "IMDb", ""])
        return 0
    if a.works_cmd == "show":
        w = conn.execute("SELECT * FROM work WHERE id=?", (a.work_id,)).fetchone()
        if w is None:
            _out(f"No work {a.work_id}.")
            return 1
        st = lib.work_progress(conn, ctx.cfg, a.work_id)
        _out(f"[{w['id']}] {w['title']} ({w['year'] or '?'}) - {w['kind']}, linked by {w['basis']}"
             + (", locked" if w["locked"] else "") + (f", IMDb {w['imdb_id']}" if w["imdb_id"] else ""))
        if st:
            _out(f"  status: {st['status']} (from media {st['lead']}); completions: {st['completion_count']}")
            for mid in st["members"]:
                m = conn.execute("SELECT identity_key FROM media WHERE id=?", (mid,)).fetchone()
                _out(f"  media {mid}: {m['identity_key']}")
        return 0
    try:
        with transaction(conn):
            if a.works_cmd == "split":
                _out(f"Media {a.media_id} is now work {works_mod.split(conn, a.media_id)} (kept apart from now on).")
            elif a.works_cmd == "link":
                works_mod.link(conn, a.media_id, a.work_id)
                _out(f"Media {a.media_id} is now part of work {a.work_id} (grouping locked).")
    except ValueError as e:
        _out(str(e))
        return 1
    if a.works_cmd == "complete":
        r = lib.mark_work(conn, ctx.cfg, a.work_id, not a.undo)
        _out(r["message"])
    return 0


def cmd_stats(ctx: Ctx) -> int:
    ctx.fresh()
    s = lib.stats(ctx.conn, ctx.args.period)
    if ctx.args.json:
        _out(lib.to_json(s))
        return 0
    _out(f"Period: {s['period']}")
    _out(f"  Viewing time:        {fmt_duration(s['viewing_seconds'])}  (pauses, seeks and stalls excluded)")
    _out(f"  Content played:      {fmt_duration(s['media_seconds_played'])}  (media time; differs at non-1x speed)")
    _out(f"  Sessions:            {s['sessions']} across {s['distinct_titles']} title(s)")
    _out(f"  Completed:           {s['completions']}  ({s['completed_movies']} movie(s), "
         f"{s['completed_episodes']} episode(s))")
    _out(f"  Rewatches completed: {s['rewatches']}")
    if s["by_category"]:
        _out("  By type:   " + ", ".join(f"{k} {fmt_duration(v['active_seconds'])}" for k, v in s["by_category"].items()))
    if s["by_source"]:
        _out("  By source: " + ", ".join(f"{k} {fmt_duration(v['active_seconds'])}" for k, v in s["by_source"].items()))
    if s["top_titles"]:
        _out("  Most watched:")
        for t in s["top_titles"]:
            _out(f"    {fmt_duration(t['active_seconds']):>9}  {t['label']}  (id {t['id']})")
    return 0


def cmd_search(ctx: Ctx) -> int:
    ctx.fresh()
    rows = lib.search(ctx.conn, " ".join(ctx.args.query))
    if ctx.args.json:
        _out(lib.to_json(rows))
        return 0
    _table([[r["id"], _trunc(r["label"], 56), r["kind"], r["category"], r["sessions"],
             "yes" if r["watched"] else "", "provisional" if r["provisional"] else ""] for r in rows],
           ["ID", "Title", "Kind", "Type", "Sessions", "Watched", ""])
    return 0


def cmd_media(ctx: Ctx) -> int:
    a = ctx.args
    conn = ctx.conn
    if a.media_cmd == "show":
        ctx.fresh()
        d = lib.media_detail(conn, a.media_id)
        if a.json:
            _out(redact_text(lib.to_json(d)))
            return 0
        m = d["media"]
        _out(f"[{m['id']}] {d['label']}")
        if d.get("merged_into"):
            _out(f"  merged into {d['merged_into']} (sessions now belong there)")
        _out(f"  kind={m['kind']} type={m['category']} identity={m['identity_key']}")
        _out(f"  provenance={m['provenance']} confidence={m['confidence']:.2f}"
             f"{' PROVISIONAL' if m['provisional'] else ''} title-from={m['title_source']}")
        if d["external_ids"]:
            _out("  ids: " + ", ".join(f"{e['namespace']}={e['value']}" for e in d["external_ids"]))
        if len(d["aliases"]) > 1:
            _out("  aliases: " + "; ".join(_trunc(x, 40) for x in d["aliases"][:8]))
        for s in d["sources"][:5]:
            _out(f"  source: {s['kind']} {redact_text(s['locator'])}")
        if d["tags"] or m["note"]:
            _out(f"  tags: {', '.join(d['tags'])}  note: {m['note'] or ''}")
        p = d["progress"]
        if p:
            _out(f"  resume {fmt_clock(p['resume_position'])} / {fmt_clock(p['duration'])} (from {p['resume_source']}), "
                 f"seen {_pct(p['coverage_seconds'], p['duration'])}, viewing time {fmt_duration(p['total_active_seconds'])}, "
                 f"completed {p['completion_count']}x, status {_status_word(p)}")
            cov = json.loads(p["coverage_json"] or "[]")
            if cov:
                _out("  watched intervals: " + ", ".join(f"{fmt_clock(x)}-{fmt_clock(y)}" for x, y in cov[:12])
                     + (" …" if len(cov) > 12 else ""))
        if d["children"]:
            _out(f"  episodes: {len(d['children'])}  e.g. " + ", ".join(f"{c['id']}" for c in d["children"][:10]))
        if d["sessions"]:
            _out("")
            _table([[s["id"][-14:], lib.fmt_time(s["started_at"]), s["source_app"],
                     f"{fmt_clock(s['start_position'])}->{fmt_clock(s['last_position'])}",
                     fmt_duration(s["active_seconds"]), s["seek_count"], s["end_reason"] or s["state"],
                     (s["completion_basis"] or "") if s["completed"] else "",
                     "rewatch" if s["is_rewatch"] else "", _trunc(s["completion_note"] or "", 40)]
                    for s in d["sessions"]],
                   ["Session", "Started", "Source", "Positions", "Viewed", "Seeks", "End", "Done", "", "Note"])
        for x in d["pending"]:
            _out(f"  ! {x['kind']}: {x['detail']}")
        return 0
    if a.media_cmd == "edit":
        lib.edit_media(conn, ctx.cfg, a.media_id, title=a.title, year=a.year, kind=a.kind, category=a.category,
                       season_number=a.season, episode_number=a.episode)
        _out(f"Updated: {display_label(conn, a.media_id)}")
        return 0
    if a.media_cmd == "merge":
        r = lib.merge_media(conn, ctx.cfg, a.source_id, a.target_id)
        _out(f"Merged media {r['from']} into {r['into']}: {r['sessions_moved']} session(s) moved, "
             f"original attribution kept for undo (`watch media split <session>`).")
        return 0
    if a.media_cmd == "split":
        new_id = lib.split_session(conn, ctx.cfg, a.session_id, title=a.title)
        _out(f"Session moved to new media {new_id}: {display_label(conn, new_id)}")
        return 0
    if a.media_cmd == "link":
        r = lib.link_anilist(conn, ctx.cfg, a.media_id, a.anilist, a.episode, a.title)
        _out(f"Linked: media {a.media_id} -> {r['into']} ({display_label(conn, r['into'])}), "
             f"{r['sessions_moved']} session(s) moved")
        return 0
    if a.media_cmd == "tag":
        tags = lib.set_tags(conn, a.media_id, add=a.add or [], remove=a.remove or [])
        _out("Tags: " + (", ".join(tags) or "(none)"))
        return 0
    if a.media_cmd == "note":
        lib.set_note(conn, a.media_id, " ".join(a.text) if a.text else None)
        _out("Note saved.")
        return 0
    if a.media_cmd == "mark":
        _out(lib.mark_watched(conn, ctx.cfg, a.media_id, not a.unwatched))
        return 0
    return 2


def cmd_pending(ctx: Ctx) -> int:
    rows = lib.pending(ctx.conn)
    _table([[r["id"], r["kind"], r["media_id"] or "", _trunc(r["detail"], 90)] for r in rows],
           ["#", "Kind", "Media", "Detail"])
    return 0


def cmd_export(ctx: Ctx) -> int:
    ctx.fresh()
    r = backup_mod.export(ctx.paths, ctx.conn, ctx.args.format, Path(ctx.args.out) if ctx.args.out else None)
    _out(f"Exported to {r['path']}")
    for t, n in r["tables"].items():
        _out(f"  {t}: {n}")
    return 0


def cmd_backup(ctx: Ctx) -> int:
    ctx.fresh()
    r = backup_mod.backup(ctx.paths, ctx.conn, Path(ctx.args.out) if ctx.args.out else None)
    _out(f"Backup written: {r['path']}")
    _out(f"  sha256 {r['sha256']}, {r['bytes']} bytes, integrity {r['integrity_check'][0]}, "
         f"schema v{r['schema_version']}, counts {r['counts']}")
    return 0


def cmd_restore(ctx: Ctx) -> int:
    p = Path(ctx.args.backup)
    if not p.exists() and (ctx.paths.backups / p).exists():
        p = ctx.paths.backups / p
    check = backup_mod.validate(p)
    if not check["ok"]:
        _out(f"Refusing to restore {p}: {check.get('error')}")
        return 1
    _out(f"Backup {p.name}: integrity ok, schema v{check['schema_version']}, counts {check['counts']}")
    if not ctx.args.yes:
        reply = input("Replace the current database with this backup? A safety copy is made first. [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            _out("Cancelled.")
            return 1
    ctx.close()
    r = backup_mod.restore(ctx.paths, ctx.cfg, p, replay_spool=not ctx.args.no_replay)
    _out(f"Restored. Safety copy of the previous database: {r.get('safety_copy')}")
    _out(f"  migrations applied: {r['migrations_applied']}; spool events replayed: {r.get('replayed_events', 0)}; "
         f"integrity: {'ok' if r['integrity']['ok'] else 'FAILED'}")
    return 0 if r["integrity"]["ok"] else 1


def cmd_doctor(ctx: Ctx) -> int:
    rep = doctor_mod.run(ctx.paths, deep=not ctx.args.quick)
    if ctx.args.json:
        _out(lib.to_json(rep.items))
        return 1 if rep.failed else 0
    marks = {"ok": "[ ok ]", "warn": "[warn]", "fail": "[FAIL]", "info": "[info]"}
    for i in rep.items:
        _out(f"{marks[i['status']]} {i['check']}: {i['detail']}")
    _out("")
    _out("Problems found." if rep.failed else "All required checks passed.")
    return 1 if rep.failed else 0


def cmd_ingest(ctx: Ctx) -> int:
    ing = Ingestor(ctx.conn, ctx.paths, ctx.cfg)
    n = ing.run_once()
    _out(f"Applied {n} event(s); {ing.duplicates_skipped} duplicate(s) skipped; {ing.errors} error(s).")
    return 0


def cmd_daemon(ctx: Ctx) -> int:
    a = ctx.args
    return daemon.run(ctx.paths, ctx.cfg, if_not_running=a.if_not_running,
                      idle_exit_minutes=0 if a.no_idle_exit else a.idle_exit_minutes, verbose=a.verbose)


def cmd_start(ctx: Ctx) -> int:
    if daemon.status(ctx.paths)["running"]:
        _out("Tracker is already running.")
        return 0
    ok = daemon.start_detached(ctx.paths, no_idle_exit=ctx.args.no_idle_exit)
    _out("Tracker started in the background." if ok else "Could not start the tracker; see logs\\daemon.log")
    return 0 if ok else 1


def cmd_stop(ctx: Ctx) -> int:
    ok = daemon.request_stop(ctx.paths)
    _out("Tracker stopped." if ok else "Tracker did not stop within 10 s; see logs\\daemon.log")
    return 0 if ok else 1


def _sync(ctx: Ctx, app: str, dry: bool) -> None:
    if app in ("anime-sh", "all"):
        if not dry:
            _apply_anime_sh_removals(ctx)
        imp = anime_adapter.import_history(ctx.conn, ctx.paths, ctx.cfg)
        res = anime_adapter.sync_back(ctx.conn, ctx.paths, ctx.cfg, dry_run=dry)
        _out(f"anime-sh: import {imp}; write-back {({k: v for k, v in res.items() if k != 'items'})}")
        for i in res.get("items", []):
            _out(f"  {i}")
    if app in ("moviebox", "all"):
        imp = moviebox_adapter.import_history(ctx.conn, ctx.paths, ctx.cfg)
        res = moviebox_adapter.sync_back(ctx.conn, ctx.paths, ctx.cfg, dry_run=dry)
        _out(f"MovieBox: import {imp}; write-back {({k: v for k, v in res.items() if k != 'items'})}")
        for i in res.get("items", []):
            _out(f"  {i}")


def cmd_sync(ctx: Ctx) -> int:
    ctx.fresh()
    _sync(ctx, ctx.args.app, ctx.args.dry_run)
    return 0


def cmd_ytdlp(ctx: Ctx) -> int:
    from . import ytdlp
    a = ctx.args.action
    if a == "update":
        print(f"update: {ytdlp.check(ctx.paths, 'manual')}")
    elif a == "rollback":
        print("rolled back" if ytdlp.rollback(ctx.paths) else "no earlier version to go back to")
    st = ytdlp.status(ctx.paths)
    print(f"yt-dlp {st['version']}  ({st['path']})")
    prev = (st.get("previous") or {}).get("version")
    if prev:
        print(f"kept for rollback: {prev}")
    if st.get("checked_at"):
        print("last checked: " + time.strftime("%Y-%m-%d %H:%M", time.localtime(st["checked_at"])))
    if st.get("bad"):
        print("not used again: " + ", ".join(st["bad"]))
    print(f"JavaScript engine: {ytdlp.js_runtime(ctx.paths) or 'none'}")
    return 0


def cmd_launch(ctx: Ctx) -> int:
    a = ctx.args
    app = a.app
    if app == "menu":
        _out("Start which player?")
        _out("  1) anime-sh      (anime)")
        _out("  2) MovieBox-TUI  (movies and series)")
        _out("  3) mpv           (a local file or a URL)")
        choice = input("Choice [1-3]: ").strip()
        app = {"1": "anime", "2": "moviebox", "3": "mpv"}.get(choice)
        if app is None:
            _out("Cancelled.")
            return 1
        if app == "mpv":
            target = input("File path or URL: ").strip().strip('"')
            if not target:
                return 1
            ctx.args.target, ctx.args.start, ctx.args.mpv_args, ctx.args.detach = target, None, [], False
            return cmd_play(ctx)
    daemon.start_detached(ctx.paths)
    ctx.fresh()
    if app == "anime":
        if ctx.cfg.apps.sync_anime_sh:
            _quiet_sync(ctx, "anime-sh")
        rc = anime_adapter.launch(ctx.paths, a.app_args)
        try:
            _apply_anime_sh_removals(ctx)
        except Exception as e:  # noqa: BLE001 - never fail the app's exit over this
            _out(f"(could not check anime-sh for removed shows: {e})")
    elif app == "moviebox":
        if ctx.cfg.apps.sync_moviebox:
            _quiet_sync(ctx, "moviebox")
        rc = moviebox_adapter.launch(ctx.paths, a.app_args)
    else:
        _out(f"unknown app {app}")
        return 2
    Ingestor(ctx.conn, ctx.paths, ctx.cfg).run_once()
    return rc


def _apply_anime_sh_removals(ctx: Ctx) -> None:
    from . import forget as forget_mod
    for r in forget_mod.apply_anime_sh_removals(ctx.paths, ctx.conn, ctx.cfg):
        _out(f"Removed {r['title']} from the watch history too (it was removed in anime-sh).")


def _quiet_sync(ctx: Ctx, app: str) -> None:
    try:
        if app == "anime-sh":
            _apply_anime_sh_removals(ctx)
            anime_adapter.import_history(ctx.conn, ctx.paths, ctx.cfg)
            anime_adapter.sync_back(ctx.conn, ctx.paths, ctx.cfg)
        else:
            moviebox_adapter.import_history(ctx.conn, ctx.paths, ctx.cfg)
            moviebox_adapter.sync_back(ctx.conn, ctx.paths, ctx.cfg)
    except Exception as e:  # noqa: BLE001 - a sync problem must not block the app
        _out(f"(progress sync with {app} skipped: {e})")


def cmd_audit(ctx: Ctx) -> int:
    from . import audit
    if ctx.args.audit_cmd == "baseline":
        out = audit.baseline(ctx.paths)
        _out(f"Baseline recorded: {out}")
        return 0
    since = None
    if ctx.args.since:
        since = time.mktime(time.strptime(ctx.args.since, "%Y-%m-%d %H:%M"))
    r = audit.check(ctx.paths, since)
    if ctx.args.json:
        _out(lib.to_json(r))
        return 0 if r["contained"] else 1
    _out(f"Changes outside the project since {r['since']}:")
    if not r["findings"]:
        _out("  none attributable to this project (program default folders, temp, PATH, Run keys,")
        _out("  file associations, scheduled tasks, services and PowerShell profiles all unchanged)")
    for f in r["findings"]:
        _out(f"  ! {json.dumps(f, ensure_ascii=False)[:400]}")
    _out("Other activity in the profile (other programs; listed for review):")
    for var, groups in r["noise"].items():
        top = ", ".join(f"{k} ({v})" for k, v in list(groups.items())[:12])
        _out(f"  {var}: {top or 'nothing'}")
    return 0 if r["contained"] else 1


def cmd_rebuild(ctx: Ctx) -> int:
    from .progress import rebuild_all
    ctx.fresh()
    with transaction(ctx.conn):
        n = rebuild_all(ctx.conn, ctx.cfg)
    _out(f"Recomputed progress for {n} media item(s) from the raw session records.")
    return 0


# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="watch", description="Portable unified watch tracker.")
    p.add_argument("--version", action="version", version=f"watchtracker {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, **kw):
        sp = sub.add_parser(name, help=help_, description=help_, **kw)
        sp.set_defaults(fn=fn)
        return sp

    add("init", cmd_init, "Create the database, config and app-local settings.")
    s = add("status", cmd_status, "Tracker and current playback status.")
    s.add_argument("--json", action="store_true")

    s = add("history", cmd_history, "Recent viewing history; `history remove <ID>` deletes a title from it.")
    s.add_argument("action", nargs="?", choices=["remove"], help="remove: delete a title's viewing records")
    s.add_argument("media_id", nargs="?", type=int, help="with remove: the ID from the history list")
    s.add_argument("--episode-only", action="store_true", help="with remove: only this episode, not the whole show")
    s.add_argument("--keep-app", action="store_true",
                   help="with remove: leave anime-sh / MovieBox's own history alone")
    s.add_argument("--yes", action="store_true", help="with remove: do not ask for confirmation")
    s.add_argument("--incomplete", action="store_true", help="only titles stopped part-way")
    s.add_argument("--type", choices=sorted(lib.TYPE_FILTERS), help="anime | movie | series | video")
    s.add_argument("--sessions", action="store_true", help="list individual viewings instead of titles")
    s.add_argument("-n", "--limit", type=int, default=50)
    s.add_argument("--json", action="store_true")

    s = add("resume", cmd_resume, "List resumable items, or resume one by media id.")
    s.add_argument("media_id", nargs="?", type=int)
    s.add_argument("--from-start", action="store_true")
    s.add_argument("--detach", action="store_true", help="do not wait for mpv to exit")
    s.add_argument("-n", "--limit", type=int, default=30)
    s.add_argument("--json", action="store_true")

    s = add("play", cmd_play, "Play a file or URL in the bundled mpv and track it. Unrecognised "
            "--option=value arguments are passed to mpv (e.g. --volume=50 --fs).")
    s.add_argument("target")
    s.add_argument("--start", type=float, help="start position in seconds")
    s.add_argument("--detach", action="store_true", help="do not wait for mpv to exit")

    s = add("watchlist", cmd_watchlist, "Manage the watchlist.")
    wl = s.add_subparsers(dest="wl_cmd", required=True)
    w = wl.add_parser("add")
    w.add_argument("title", nargs="+")
    w.add_argument("--media", type=int, help="link to a known media id")
    w.add_argument("--note")
    w = wl.add_parser("list")
    w.add_argument("--all", action="store_true", help="include removed entries")
    w.add_argument("--json", action="store_true")
    w = wl.add_parser("remove")
    w.add_argument("entry_id", type=int)

    s = add("works", cmd_works, "One record per film / show across sources (local, MovieBox, 4KHDHub).")
    wk = s.add_subparsers(dest="works_cmd", required=True)
    w = wk.add_parser("list", help="films and shows with their sources")
    w.add_argument("--multi", action="store_true", help="only those found on two or more sources")
    w.add_argument("--json", action="store_true")
    w = wk.add_parser("show", help="one work: its sources and status")
    w.add_argument("work_id", type=int)
    w = wk.add_parser("split", help="take a source's record out of its work (not regrouped again)")
    w.add_argument("media_id", type=int)
    w = wk.add_parser("link", help="put a source's record into a work (e.g. an ambiguous one)")
    w.add_argument("media_id", type=int)
    w.add_argument("work_id", type=int)
    w = wk.add_parser("complete", help="mark a film completed across its sources (--undo removes manual marks)")
    w.add_argument("work_id", type=int)
    w.add_argument("--undo", action="store_true")

    s = add("stats", cmd_stats, "Viewing-time, completion and rewatch statistics.")
    s.add_argument("--period", choices=["day", "week", "month", "year", "all"], default="all")
    s.add_argument("--json", action="store_true")

    s = add("search", cmd_search, "Search known media.")
    s.add_argument("query", nargs="+")
    s.add_argument("--json", action="store_true")

    s = add("media", cmd_media, "Inspect and correct media identity.")
    md = s.add_subparsers(dest="media_cmd", required=True)
    m = md.add_parser("show", help="identifiers, progress and every viewing session")
    m.add_argument("media_id", type=int)
    m.add_argument("--json", action="store_true")
    m = md.add_parser("edit", help="correct title/year/type/season/episode")
    m.add_argument("media_id", type=int)
    m.add_argument("--title")
    m.add_argument("--year", type=int)
    m.add_argument("--kind", choices=["movie", "series", "episode", "video"])
    m.add_argument("--category", choices=["anime", "tv", "film", "other"])
    m.add_argument("--season", type=int)
    m.add_argument("--episode", type=float)
    m = md.add_parser("merge", help="move all sessions of SOURCE into TARGET")
    m.add_argument("source_id", type=int)
    m.add_argument("target_id", type=int)
    m = md.add_parser("split", help="move one session to a new media record")
    m.add_argument("session_id")
    m.add_argument("--title")
    m = md.add_parser("link", help="attach a record to an AniList id (merges into it)")
    m.add_argument("media_id", type=int)
    m.add_argument("--anilist", type=int, required=True)
    m.add_argument("--episode", type=float)
    m.add_argument("--title")
    m = md.add_parser("tag")
    m.add_argument("media_id", type=int)
    m.add_argument("--add", nargs="*")
    m.add_argument("--remove", nargs="*")
    m = md.add_parser("note")
    m.add_argument("media_id", type=int)
    m.add_argument("text", nargs="*")
    m = md.add_parser("mark", help="manually mark watched (or --unwatched)")
    m.add_argument("media_id", type=int)
    m.add_argument("--unwatched", action="store_true")

    add("pending", cmd_pending, "Identity questions that need a decision.")

    s = add("export", cmd_export, "Export data as JSON or CSV.")
    s.add_argument("--format", choices=["json", "csv"], required=True)
    s.add_argument("--out")

    s = add("backup", cmd_backup, "Create a consistent, verified database backup.")
    s.add_argument("--out")

    s = add("restore", cmd_restore, "Restore a validated backup (makes a safety copy first).")
    s.add_argument("backup")
    s.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    s.add_argument("--no-replay", action="store_true", help="do not replay archived player events")

    s = add("doctor", cmd_doctor, "Diagnose player, configuration, database and integrations.")
    s.add_argument("--quick", action="store_true", help="skip the headless mpv test")
    s.add_argument("--json", action="store_true")

    add("ingest", cmd_ingest, "Ingest queued player events now.")
    s = add("daemon", cmd_daemon, "Run the background ingester in this process.")
    s.add_argument("--if-not-running", action="store_true")
    s.add_argument("--no-idle-exit", action="store_true")
    s.add_argument("--idle-exit-minutes", type=float, default=60.0)
    s.add_argument("--verbose", action="store_true")
    s = add("start", cmd_start, "Start the background ingester.")
    s.add_argument("--no-idle-exit", action="store_true")
    add("stop", cmd_stop, "Stop the background ingester.")

    s = add("ytdlp", cmd_ytdlp, "The YouTube extractor: which version is used, update it now, or go back one version.")
    s.add_argument("action", nargs="?", choices=["status", "update", "rollback"], default="status")
    s = add("sync", cmd_sync, "Import app history and write newer canonical progress back to the apps.")
    s.add_argument("app", choices=["anime-sh", "moviebox", "all"], nargs="?", default="all")
    s.add_argument("--dry-run", action="store_true")

    s = add("launch", cmd_launch, "Start anime-sh, MovieBox-TUI, or a menu.")
    s.add_argument("app", choices=["anime", "moviebox", "menu"])
    s.add_argument("app_args", nargs=argparse.REMAINDER)

    add("rebuild", cmd_rebuild, "Recompute derived progress from raw session records.")

    s = add("audit", cmd_audit, "Check that nothing outside the project folder was changed.")
    au = s.add_subparsers(dest="audit_cmd", required=True)
    au.add_parser("baseline", help="record the current state outside the project")
    a2 = au.add_parser("check", help="compare against the baseline")
    a2.add_argument("--since", help='"YYYY-MM-DD HH:MM" instead of the baseline time')
    a2.add_argument("--json", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    mpv_extra: list[str] = []
    if argv[:1] == ["play"]:
        # Everything after a literal "--" goes to mpv; so does any option the
        # tracker does not know (PowerShell drops a bare "--" from $args).
        if "--" in argv:
            i = argv.index("--")
            argv, mpv_extra = argv[:i], argv[i + 1:]
        args, unknown = parser.parse_known_args(argv)
        bad = [u for u in unknown if not u.startswith("--")]
        if bad:
            parser.error(f"unrecognized arguments: {' '.join(bad)}")
        args.mpv_args = unknown + mpv_extra
    else:
        args = parser.parse_args(argv)
    if getattr(args, "app_args", None) and args.app_args[:1] == ["--"]:
        args.app_args = args.app_args[1:]
    try:
        ctx = Ctx(args)
    except ConfigError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2
    try:
        return args.fn(ctx)
    except (lib.NotFound, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        ctx.close()
