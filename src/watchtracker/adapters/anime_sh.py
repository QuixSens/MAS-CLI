"""anime-sh adapter.

anime-sh keeps its own SQLite store (anime.db: progress, history, downloads,
cached AniList metadata). With the integration patch it:
  * reads its config/data/cache base from ANIME_SH_HOME (set here, per process);
  * passes the AniList id + episode of every launch to mpv as
    --script-opts-append=watchtracker-identity=<base64 JSON>;
  * accepts `anime play anilist:<id>` so `watch resume` can open the exact show.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .. import identity as ident_mod
from .. import progress
from .. import works as works_mod
from ..library import removed_at
from ..config import Config
from ..db import now_ms, transaction
from ..paths import Paths
from ..proc import run_foreground
from ..winproc import FileLock
from . import SAME_OBSERVATION_MARGIN_MS

APP = "anime-sh"


def home(paths: Paths) -> Path:
    return paths.apps_state / "anime-sh"


def app_db_path(paths: Paths) -> Path:
    return home(paths) / "data" / "anime.db"


def child_env(paths: Paths) -> dict:
    env = os.environ.copy()
    tmp = paths.tmp / "anime-sh"
    tmp.mkdir(parents=True, exist_ok=True)
    env.update({
        "ANIME_SH_HOME": str(home(paths)),
        "ANIME_SH_DOWNLOADS__DIR": str(paths.downloads / "anime"),
        "TMP": str(tmp), "TEMP": str(tmp),
        "PYTHONNOUSERSITE": "1",
        "PYTHONPYCACHEPREFIX": str(paths.cache / "pycache"),
        "XDG_CACHE_HOME": str(paths.cache),
        # Bundled mpv (and ffmpeg for `anime download`) first on this child's PATH.
        "PATH": os.pathsep.join([str(paths.mpv_dir), str(paths.ffmpeg_dir), env.get("PATH", "")]),
    })
    return env


def command(paths: Paths, args: list[str]) -> list[str]:
    return [str(paths.python_exe), "-s", str(paths.root / "src" / "run_anime_sh.py"), *args]


def _iso_ms(value: str | None) -> int | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _open_app_db(paths: Paths) -> sqlite3.Connection | None:
    p = app_db_path(paths)
    if not p.exists():
        return None
    conn = sqlite3.connect(str(p), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def last_audio(paths: Paths, aid: int) -> str | None:
    """"sub" / "dub": the audio anime-sh last actually played this show in
    (its provider_map, newest verified first), or None when it never recorded one."""
    try:
        app = _open_app_db(paths)
    except sqlite3.Error:
        return None
    if app is None:
        return None
    try:
        row = app.execute("SELECT audio FROM provider_map WHERE anilist_id=? AND verified_at IS NOT NULL"
                          " ORDER BY verified_at DESC LIMIT 1", (aid,)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        app.close()
    return None if row is None else str(row["audio"]).lower()


def _anime_meta(app, aid: int) -> dict:
    try:
        row = app.execute("SELECT * FROM anime WHERE anilist_id=?", (aid,)).fetchone()
    except sqlite3.Error:
        row = None
    if row is None:
        return {}
    keys = row.keys()
    return {
        "title": row["title_english"] or row["title_romaji"] or row["title_native"],
        "aliases": [t for t in (row["title_romaji"], row["title_english"], row["title_native"]) if t],
        "mal": row["mal_id"], "year": row["year"], "format": row["format"],
        "episodes": row["episodes"] if "episodes" in keys else None,
    }


def _ident(app, aid: int, episode: float | None) -> dict:
    meta = _anime_meta(app, aid)
    d = {"src": APP, "anilist": aid, "episode": episode}
    for k in ("title", "aliases", "mal", "year", "format", "episodes"):
        if meta.get(k) is not None:
            d[k] = meta[k]
    if not d.get("title"):
        d["title"] = f"AniList {aid}"
    return d


def import_history(conn, paths: Paths, cfg: Config) -> dict:
    """Import anime-sh progress the tracker has not observed, and register the
    files of finished downloads so playing them directly in mpv is identified."""
    app = _open_app_db(paths)
    report = {"progress_rows": 0, "imported": 0, "skipped_older_or_same": 0, "downloads_linked": 0}
    if app is None:
        report["note"] = "no anime-sh database yet"
        return report
    try:
        rows = app.execute("SELECT * FROM progress").fetchall()
        try:
            downloads = app.execute(
                "SELECT anilist_id, episode, path FROM downloads WHERE path IS NOT NULL").fetchall()
        except sqlite3.Error:
            downloads = []
        with transaction(conn):
            for r in rows:
                report["progress_rows"] += 1
                aid, ep = int(r["anilist_id"]), float(r["episode"])
                ident = _ident(app, aid, ep)
                mid = ident_mod.resolve_anime_sh(conn, ident)
                app_ts = _iso_ms(r["updated_at"])
                if app_ts is None:
                    continue
                newest = conn.execute(
                    "SELECT MAX(COALESCE(last_position_at, started_at)) FROM playback_session WHERE media_id=?",
                    (mid,)).fetchone()[0]
                if newest is not None and app_ts <= newest + SAME_OBSERVATION_MARGIN_MS:
                    report["skipped_older_or_same"] += 1
                    continue
                if app_ts <= removed_at(conn, mid):          # removed from the history after the app saw it
                    report["skipped_removed"] = report.get("skipped_removed", 0) + 1
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO imported_progress(media_id, source, import_key, position, duration,"
                    " completed, observed_at, imported_at) VALUES (?,?,?,?,?,?,?,?)",
                    (mid, APP, f"{APP}:{aid}:{ep:g}:{r['updated_at']}", float(r["position_s"]),
                     float(r["duration_s"]) or None, int(r["completed"]), app_ts, now_ms()))
                if cur.rowcount:
                    report["imported"] += 1
                    progress.recompute(conn, mid, cfg)
            for d in downloads:
                path = d["path"]
                if not path or not os.path.exists(path):
                    continue
                mid = ident_mod.resolve_anime_sh(conn, _ident(app, int(d["anilist_id"]), float(d["episode"])))
                ident_mod.add_source(conn, mid, "file", os.path.normpath(path), replayable=True)
                report["downloads_linked"] += 1
            works_mod.sync(conn)                       # titles first seen in the app's history
            conn.execute("INSERT INTO app_sync_log(app, direction, item_key, detail, at) VALUES (?,?,?,?,?)",
                         (APP, "import", "*", str(report), now_ms()))
    finally:
        app.close()
    return report


def _media_episode(row) -> tuple[int, float] | None:
    key = row["identity_key"]
    parts = key.split(":")
    if len(parts) < 2 or parts[0] != "anilist":
        return None
    try:
        aid = int(parts[1])
    except ValueError:
        return None
    if len(parts) == 2:
        return (aid, 1.0) if row["kind"] == "movie" else None
    if parts[2].startswith("e"):
        try:
            return aid, float(parts[2][1:])
        except ValueError:
            return None
    return None


def tui_lock(paths: Paths) -> FileLock:
    """Held by `launch` while the anime-sh TUI/CLI runs as its own process."""
    return FileLock(str(paths.run / "anime-sh.lock"))


def tui_running(paths: Paths) -> bool:
    return tui_lock(paths).held_elsewhere()


def sync_back(conn, paths: Paths, cfg: Config, *, dry_run: bool = False,
              only: tuple[int, float] | None = None) -> dict:
    """Write canonical progress that is newer than anime-sh's own into its
    progress table, so its Continue Watching / resume agree with the tracker.

    `only=(anilist_id, episode)` limits it to the one episode about to be
    played in-process (the website). That scoped form also stands back while
    the anime-sh TUI runs as a separate process, which may hold its own view of
    the same rows; the unscoped form (CLI, before launching anime-sh) is
    unchanged."""
    report = {"candidates": 0, "updated": 0, "skipped_app_newer": 0, "dry_run": dry_run, "items": []}
    if only is not None and tui_running(paths):
        report["note"] = "anime-sh is open in another window; its progress was left alone"
        return report
    app = _open_app_db(paths)
    if app is None:
        report["note"] = "no anime-sh database yet"
        return report
    try:
        rows = conn.execute(
            "SELECT m.id, m.identity_key, m.kind, m.title, m.year, m.episode_count, mp.* FROM media m"
            " JOIN media_progress mp ON mp.media_id = m.id"
            " WHERE m.identity_key LIKE 'anilist:%' AND m.merged_into IS NULL"
            " AND mp.resume_at IS NOT NULL").fetchall()
        writes = []
        for r in rows:
            target = _media_episode(r)
            if target is None:
                continue
            if only is not None and (target[0], float(target[1])) != (int(only[0]), float(only[1])):
                continue
            if (r["resume_source"] or "").startswith(f"import:{APP}"):
                continue
            report["candidates"] += 1
            aid, ep = target
            cur = app.execute("SELECT * FROM progress WHERE anilist_id=? AND episode=?", (aid, ep)).fetchone()
            app_ts = _iso_ms(cur["updated_at"]) if cur else None
            pos = int(round(r["resume_position"] or 0))
            completed = int(r["latest_completed"] or 0)
            if cur is not None and app_ts is not None and app_ts >= r["resume_at"] - 1000:
                report["skipped_app_newer"] += 1
                continue
            if cur is not None and abs(cur["position_s"] - pos) < 1 and cur["completed"] == completed:
                continue
            writes.append((aid, ep, pos, int(round(r["duration"] or 0)), completed, r["resume_at"], r["title"]))
        if not dry_run and writes:
            app.execute("BEGIN IMMEDIATE")
            try:
                for aid, ep, pos, dur, completed, at, title in writes:
                    iso = datetime.fromtimestamp(at / 1000, timezone.utc).isoformat()
                    app.execute(
                        "INSERT INTO progress(anilist_id, episode, position_s, duration_s, completed, updated_at)"
                        " VALUES (?,?,?,?,?,?) ON CONFLICT(anilist_id, episode) DO UPDATE SET"
                        " position_s=excluded.position_s, duration_s=excluded.duration_s,"
                        " completed=excluded.completed,"
                        " updated_at=MAX(progress.updated_at, excluded.updated_at)",
                        (aid, ep, pos, dur, completed, iso))
                    # So the row has a title even if anime-sh never cached this show.
                    app.execute("INSERT OR IGNORE INTO anime(anilist_id, title_english) VALUES (?, ?)",
                                (aid, title))
                app.execute("COMMIT")
            except BaseException:
                app.execute("ROLLBACK")
                raise
            with transaction(conn):
                for aid, ep, pos, _dur, completed, _at, _t in writes:
                    conn.execute(
                        "INSERT INTO app_sync_log(app, direction, item_key, detail, at) VALUES (?,?,?,?,?)",
                        (APP, "write", f"{aid}:{ep:g}", f"position={pos} completed={completed}", now_ms()))
        report["updated"] = len(writes)
        report["items"] = [f"anilist:{a} ep {e:g} -> {p}s{' (completed)' if c else ''}"
                           for a, e, p, _d, c, _at, _t in writes]
    finally:
        app.close()
    return report


def launch(paths: Paths, args: list[str]) -> int:
    if not (paths.anime_sh_env / "anime_sh").exists():
        print("anime-sh is not installed in envs\\anime-sh. Run .\\Setup-WatchTracker.ps1.")
        return 2
    # Lets the website see that anime-sh runs as its own process (see sync_back(only=...)).
    # A second anime-sh window simply runs without it.
    lock = tui_lock(paths)
    held = lock.acquire()
    try:
        return run_foreground(command(paths, args), env=child_env(paths), cwd=str(paths.root))
    finally:
        if held:
            lock.release()


def forget(paths: Paths, anilist_id: int, episode: float | None = None) -> dict:
    """Remove a show (or one episode) from anime-sh's own history: its
    progress rows (Continue Watching, resume) and history entries - the same
    thing the TUI's `x` does. Favourites and AniList are untouched."""
    app = _open_app_db(paths)
    if app is None:
        return {"progress": 0, "history": 0, "note": "no anime-sh database"}
    try:
        where, args = "anilist_id=?", [anilist_id]
        if episode is not None:
            where, args = "anilist_id=? AND episode=?", [anilist_id, float(episode)]
        app.execute("BEGIN IMMEDIATE")
        try:
            p = app.execute(f"DELETE FROM progress WHERE {where}", args).rowcount
            h = app.execute(f"DELETE FROM history WHERE {where}", args).rowcount
            app.execute("COMMIT")
        except BaseException:
            app.execute("ROLLBACK")
            raise
        return {"progress": p, "history": h}
    finally:
        app.close()


def detect_removals(conn, paths: Paths) -> list[int]:
    """AniList ids that were in anime-sh's history at the last sync and are
    gone now - shows you removed in anime-sh (TUI `x`, `anime unmark`).

    Refuses to report a mass disappearance (an emptied, reset or replaced
    anime-sh database looks exactly like "everything was removed"); those are
    left for an explicit `watch history remove`."""
    from ..db import kv_get, kv_set
    app = _open_app_db(paths)
    if app is None:
        return []
    try:
        current = {int(r[0]) for r in app.execute(
            "SELECT anilist_id FROM progress UNION SELECT anilist_id FROM history")}
    finally:
        app.close()
    raw = kv_get(conn, "anime-sh.known_ids")
    known = set(json.loads(raw)) if raw else None
    with transaction(conn):
        kv_set(conn, "anime-sh.known_ids", json.dumps(sorted(current)))
    if known is None:
        return []
    missing = sorted(known - current)
    if not missing:
        return []
    if not current or (len(missing) > 3 and len(missing) > len(known) // 2):
        with transaction(conn):
            conn.execute("INSERT INTO app_sync_log(app, direction, item_key, detail, at) VALUES (?,?,?,?,?)",
                         (APP, "removal-ignored", "*", f"{len(missing)} of {len(known)} shows vanished at once",
                          now_ms()))
        return []
    return missing
