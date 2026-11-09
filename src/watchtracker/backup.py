"""Consistent backups, validated restore, and JSON/CSV export.

Backups use SQLite's online backup API, which copies a transactionally
consistent snapshot even while the ingester is writing. Every backup is
integrity-checked after it is written and gets a .sha256 sidecar.

Restore validates the candidate first, stops the ingester, saves a safety copy
of the current database, copies the backup into place with the same API, runs
any pending migrations, and then replays archived spool files so viewing that
happened after the backup was taken is reconstructed (events are idempotent,
so anything already in the backup is skipped).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from . import daemon
from .config import Config
from .db import connect, integrity_report, latest_version, migrate, now_ms, schema_version
from .ingest import Ingestor
from .paths import Paths

DAILY_LABEL = "daily"
DAILY_EVERY_S = 24 * 3600
EXPORT_TABLES = ["media", "media_alias", "media_external_id", "media_source", "media_tag",
                 "media_progress", "playback_session", "session_segment", "session_event",
                 "completion", "imported_progress", "watchlist", "pending_reconciliation",
                 "player_instance"]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(paths: Paths, conn: sqlite3.Connection, out: Path | None = None, label: str = "watch") -> dict:
    paths.backups.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = out or (paths.backups / f"{label}-{stamp}.db")
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}-{now_ms() % 100000}{dest.suffix}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(dest))
    try:
        conn.backup(target)
        target.execute("PRAGMA journal_mode=DELETE")
    finally:
        target.close()
    check = validate(dest)
    if not check["ok"]:
        raise RuntimeError(f"backup failed verification: {check}")
    digest = _sha256(dest)
    dest.with_name(dest.name + ".sha256").write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
    return {"path": str(dest), "sha256": digest, "bytes": dest.stat().st_size, **check}


def daily(paths: Paths, conn: sqlite3.Connection, keep: int) -> dict | None:
    """A verified copy if the newest daily one is a day old, keeping the newest
    `keep`. Returns the backup made, or None if none was due."""
    if keep <= 0:
        return None
    paths.backups.mkdir(parents=True, exist_ok=True)
    existing = sorted(paths.backups.glob(f"{DAILY_LABEL}-*.db"), key=lambda p: p.stat().st_mtime)
    if existing and time.time() - existing[-1].stat().st_mtime < DAILY_EVERY_S:
        return None
    made = backup(paths, conn, label=DAILY_LABEL)
    existing.append(Path(made["path"]))
    for old in existing[:-keep]:
        old.unlink(missing_ok=True)
        old.with_name(old.name + ".sha256").unlink(missing_ok=True)
    return made


def validate(path: Path) -> dict:
    if not path.exists():
        return {"ok": False, "error": "file not found"}
    side = path.with_name(path.name + ".sha256")
    if side.exists():
        expected = side.read_text(encoding="utf-8").split()[0]
        if expected != _sha256(path):
            return {"ok": False, "error": "sha256 does not match the .sha256 sidecar"}
    try:
        c = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        try:
            ic = [r[0] for r in c.execute("PRAGMA integrity_check")]
            version = schema_version(c)
            counts = {}
            for t in ("media", "playback_session", "completion"):
                try:
                    counts[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                except sqlite3.Error:
                    counts[t] = None
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        return {"ok": False, "error": f"not a valid SQLite database: {e}"}
    ok = ic == ["ok"] and 1 <= version <= latest_version()
    return {"ok": ok, "integrity_check": ic, "schema_version": version, "counts": counts,
            **({} if ok else {"error": "integrity check failed or unknown schema version"})}


def restore(paths: Paths, cfg: Config, backup_path: Path, *, replay_spool: bool = True) -> dict:
    check = validate(backup_path)
    if not check["ok"]:
        raise RuntimeError(f"refusing to restore: {check.get('error')} ({check})")
    was_running = daemon.status(paths)["running"]
    if was_running and not daemon.request_stop(paths):
        raise RuntimeError("could not stop the background ingester; stop players and retry")
    report = {"validated": check, "daemon_was_running": was_running}
    if paths.db.exists():
        cur = connect(paths.db)
        try:
            report["safety_copy"] = backup(paths, cur, label="pre-restore")["path"]
        finally:
            cur.close()
    src = sqlite3.connect(f"{backup_path.resolve().as_uri()}?mode=ro", uri=True)
    dst = connect(paths.db)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=WAL")
        report["migrations_applied"] = migrate(dst)
        if replay_spool:
            report["replayed_events"] = replay_archive(paths, cfg, dst)
            ing = Ingestor(dst, paths, cfg)
            report["ingested_live"] = ing.run_once()
        report["integrity"] = integrity_report(dst)
    finally:
        src.close()
        dst.close()
    if was_running:
        daemon.start_detached(paths)
    return report


def replay_archive(paths: Paths, cfg: Config, conn) -> int:
    """Re-apply archived spool files. Already-applied events are skipped by
    their (instance, seq), so this only adds what the database is missing."""
    from .db import transaction
    from . import progress
    ing = Ingestor(conn, paths, cfg)
    applied = 0
    files = sorted(paths.spool_archive.rglob("*.jsonl")) if paths.spool_archive.exists() else []
    for f in files:
        events = []
        with open(f, "rb") as fh:
            for raw in fh.read().split(b"\n"):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                if isinstance(ev, dict) and "iid" in ev and isinstance(ev.get("seq"), int):
                    events.append(ev)
        if not events:
            continue
        with transaction(conn):
            touched: set[int] = set()
            for ev in events:
                if ing._apply(ev, f.name, touched):
                    applied += 1
            # Archived means the instance finished; close anything left open.
            for (iid,) in {(e["iid"],) for e in events}:
                st = conn.execute("SELECT status FROM player_instance WHERE id=?", (iid,)).fetchone()
                if st and st[0] == "active":
                    for s in conn.execute("SELECT id, last_position_at, started_at FROM playback_session"
                                          " WHERE instance_id=? AND state='active'", (iid,)).fetchall():
                        ing._close_session(s[0], s[1] or s[2], "crash", touched, crashed=True)
                    conn.execute("UPDATE player_instance SET status='crashed' WHERE id=?", (iid,))
            conn.execute(
                "INSERT INTO spool_file(name, instance_id, offset, size_seen, status, first_seen, updated_at)"
                " VALUES (?,?,?,?, 'archived', ?, ?) ON CONFLICT(name) DO UPDATE SET status='archived'",
                (f.name, events[0]["iid"], f.stat().st_size, f.stat().st_size, now_ms(), now_ms()))
            for mid in touched:
                progress.recompute(conn, mid, cfg)
    return applied


def export(paths: Paths, conn, fmt: str, out: Path | None = None) -> dict:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    paths.exports.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        dest = out or (paths.exports / f"watch-export-{stamp}.json")
        data = {"exported_at": now_ms(), "schema_version": schema_version(conn), "tables": {}}
        for t in EXPORT_TABLES:
            data["tables"][t] = [dict(r) for r in conn.execute(f"SELECT * FROM {t}")]
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, dest)
        return {"path": str(dest), "tables": {t: len(v) for t, v in data["tables"].items()}}
    if fmt == "csv":
        dest = out or (paths.exports / f"watch-export-{stamp}")
        dest.mkdir(parents=True, exist_ok=True)
        counts = {}
        for t in EXPORT_TABLES:
            cur = conn.execute(f"SELECT * FROM {t}")
            cols = [c[0] for c in cur.description]
            rows = cur.fetchall()
            with open(dest / f"{t}.csv", "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows([tuple(r) for r in rows])
            counts[t] = len(rows)
        # A flat, human-friendly view of viewing history.
        with open(dest / "history.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["session_id", "started", "ended", "media_id", "title", "kind", "category",
                        "season", "episode", "source_app", "start_position_s", "last_position_s",
                        "duration_s", "viewing_seconds", "media_seconds_played", "end_reason",
                        "completed", "completion_basis", "rewatch"])
            for r in conn.execute(
                    "SELECT s.*, m.title, m.kind, m.category, m.season_number, m.episode_number"
                    " FROM playback_session s LEFT JOIN media m ON m.id=s.media_id ORDER BY s.started_at"):
                w.writerow([r["id"], _iso(r["started_at"]), _iso(r["ended_at"]), r["media_id"], r["title"],
                            r["kind"], r["category"], r["season_number"], r["episode_number"],
                            r["source_app"], r["start_position"], r["last_position"], r["duration"],
                            round(r["active_seconds"] or 0, 2), round(r["media_seconds"] or 0, 2),
                            r["end_reason"], r["completed"], r["completion_basis"], r["is_rewatch"]])
        return {"path": str(dest), "tables": counts}
    raise ValueError("format must be json or csv")


def _iso(ms):
    if not ms:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ms / 1000))
