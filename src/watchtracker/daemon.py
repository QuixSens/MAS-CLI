"""Background ingester process.

One instance at a time (an OS file lock that disappears with the process).
It polls the spool folder - cheap directory and size checks - every
`poll_interval` seconds while players are active and every second otherwise,
commits new events, recovers crashed players, writes a heartbeat file that
the mpv script and the CLI use to tell whether it is running, and exits on a
stop flag, or after `idle_exit_minutes` with no player activity (mpv and the
launchers start it again on demand).
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sqlite3
import subprocess
import sys
import threading
import time

from . import sync, ytdlp
from .config import Config
from .db import kv_set, open_db, transaction
from .ingest import Ingestor
from .paths import Paths
from .player_ctl import CHECK_EVERY_S, PlayerWatch
from .winproc import FileLock, pid_alive, self_usage

log = logging.getLogger("watchtracker.daemon")

HEARTBEAT_EVERY_S = 5.0
IDLE_POLL_S = 1.0
BACKUP_CHECK_EVERY_S = 3600.0
HEARTBEAT_FRESH_S = 20.0


def setup_logging(paths: Paths, name: str = "daemon", verbose: bool = False) -> None:
    paths.logs.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        paths.logs / f"{name}.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("watchtracker")
    for old in root.handlers:      # a restart in the same process (Android) must not leak the file
        old.close()
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)


def status(paths: Paths) -> dict:
    hb_age = None
    if paths.heartbeat.exists():
        hb_age = time.time() - paths.heartbeat.stat().st_mtime
    info = {}
    if paths.daemon_pid.exists():
        try:
            info = json.loads(paths.daemon_pid.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
    locked = FileLock(str(paths.daemon_lock)).held_elsewhere()
    return {
        "running": locked,
        "pid": info.get("pid") if locked else None,
        "started_at": info.get("started_at") if locked else None,
        "heartbeat_age_s": hb_age,
        "heartbeat_fresh": hb_age is not None and hb_age < HEARTBEAT_FRESH_S,
    }


def start_detached(paths: Paths, *, no_idle_exit: bool = False) -> bool:
    """Start the daemon as a hidden background process (no console window).

    With WATCHTRACKER_INPROCESS_DAEMON=1 (Android: one app process, no pythonw) the
    same loop runs in a daemon thread of this process instead - once per process."""
    if os.environ.get("WATCHTRACKER_INPROCESS_DAEMON") == "1":
        return _ensure_inprocess(paths, no_idle_exit=no_idle_exit)
    if status(paths)["running"]:
        return False
    exe = paths.pythonw_exe if paths.pythonw_exe.exists() else sys.executable
    args = [str(exe), "-s", "-E", str(paths.entry_script), "daemon", "--if-not-running"]
    if no_idle_exit:
        args.append("--no-idle-exit")
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED | NEW_GROUP | NO_WINDOW
    subprocess.Popen(args, cwd=str(paths.root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    for _ in range(50):
        if status(paths)["running"]:
            return True
        time.sleep(0.1)
    return status(paths)["running"]


def code_mtime(paths: Paths) -> float:
    """When the tracker's own code last changed (newest .py under src\\watchtracker)."""
    newest = 0.0
    for p in (paths.root / "src" / "watchtracker").rglob("*.py"):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def restart_if_stale(paths: Paths) -> bool:
    """Restart a running tracker that started before its code last changed, so a fix reaches the
    recording without a manual Stop/Start-WatchTracker (a website restart alone used to leave the old
    code running: a Drive play was then recorded as a bare URL). Safe while a film plays: players keep
    queueing events in data\\spool and the new tracker reads on from there."""
    if os.environ.get("WATCHTRACKER_INPROCESS_DAEMON") == "1":
        return False
    st = status(paths)
    if not st["running"] or not st["started_at"] or st["started_at"] / 1000 >= code_mtime(paths):
        return False
    try:
        info = json.loads(paths.daemon_pid.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    log.info("tracker code changed since it started: restarting it")
    if not request_stop(paths, timeout=20):
        log.warning("the old tracker did not stop in time; leaving it running")
        return False
    return start_detached(paths, no_idle_exit=info.get("idle_exit") is False)


def request_stop(paths: Paths, timeout: float = 10.0) -> bool:
    st = status(paths)
    if not st["running"]:
        return True
    paths.run.mkdir(parents=True, exist_ok=True)
    paths.stop_flag.write_text(str(time.time()), encoding="utf-8")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not status(paths)["running"]:
            return True
        time.sleep(0.1)
    return False


_inproc_lock = threading.Lock()
_inproc: dict = {}          # {"thread": Thread, "stop": Event} of the in-process ingester


def run_in_thread(paths: Paths, cfg: Config, stop_event: threading.Event | None = None, *,
                  idle_exit_minutes: float = 0.0) -> threading.Thread:
    """Run the ingester loop (ingest, heartbeat, metrics, pruning, backups) in a daemon
    thread of this process. Same file lock as the detached daemon, so a second instance
    (thread or process) simply does not start; the thread ends when `stop_event` is set."""
    stop_event = stop_event or threading.Event()
    t = threading.Thread(target=run, args=(paths, cfg),
                         kwargs={"if_not_running": True, "idle_exit_minutes": idle_exit_minutes,
                                 "stop_event": stop_event},
                         name="watchtracker-ingester", daemon=True)
    t.start()
    return t


def _ensure_inprocess(paths: Paths, *, no_idle_exit: bool = False) -> bool:
    with _inproc_lock:
        th = _inproc.get("thread")
        if th is not None and th.is_alive():
            return False
        if status(paths)["running"]:        # another instance holds the lock
            return False
        from .config import load_config
        stop = threading.Event()
        th = run_in_thread(paths, load_config(paths.config_file), stop)
        _inproc.update(thread=th, stop=stop)
    for _ in range(50):
        if status(paths)["running"]:
            return True
        time.sleep(0.1)
    return status(paths)["running"]


def stop_inprocess(timeout: float = 10.0) -> bool:
    """Stop the in-process ingester (final ingest included). True when it has ended."""
    with _inproc_lock:
        th, stop = _inproc.get("thread"), _inproc.get("stop")
    if th is None:
        return True
    stop.set()
    th.join(timeout)
    return not th.is_alive()


def run(paths: Paths, cfg: Config, *, if_not_running: bool = False, idle_exit_minutes: float = 60.0,
        verbose: bool = False, stop_event: threading.Event | None = None) -> int:
    paths.ensure()
    lock = FileLock(str(paths.daemon_lock))
    if not lock.acquire():
        return 0 if if_not_running else 3
    setup_logging(paths, "daemon", verbose)
    try:
        if paths.stop_flag.exists():
            paths.stop_flag.unlink()
        paths.daemon_pid.write_text(json.dumps({"pid": os.getpid(), "started_at": int(time.time() * 1000),
                                                "idle_exit": idle_exit_minutes > 0}), encoding="utf-8")
        conn = open_db(paths.db)
        ing = Ingestor(conn, paths, cfg)
        log.info("daemon started (pid %s, poll %.2fs)", os.getpid(), cfg.ingest.poll_interval)
        last_hb = 0.0
        last_activity = time.time()
        last_metrics = time.time()
        last_prune = 0.0
        last_backup = 0.0
        last_watch = 0.0
        last_ytdlp = 0.0
        watch = PlayerWatch()
        sync_stop = threading.Event()
        threading.Thread(target=sync.loop, args=(paths, cfg, sync_stop), name="watchtracker-sync", daemon=True).start()
        while True:
            if paths.stop_flag.exists() or (stop_event is not None and stop_event.is_set()):
                log.info("stop requested")
                break
            try:
                n = ing.run_once()
                if n:
                    last_activity = time.time()
                # Fast polling as soon as any player has a live spool file -
                # not only once its first events are in the database, or the
                # first checkpoints of a new player would wait a whole idle
                # interval.
                active = ing.active_instances() or _spool_has_files(paths)
                if active:
                    last_activity = time.time()
            except sqlite3.OperationalError as e:
                log.warning("database busy, retrying: %s", e)
                active = 1
                time.sleep(0.5)
            except Exception:
                log.exception("ingest cycle failed")
                active = 0
                time.sleep(1.0)
            now = time.time()
            if now - last_watch >= CHECK_EVERY_S:
                last_watch = now
                try:
                    if ing.active_instances():
                        watch.check(conn)
                except Exception:          # a watch problem must never stop tracking
                    log.exception("player watch failed")
            if now - last_hb >= HEARTBEAT_EVERY_S:
                paths.heartbeat.write_text(str(now), encoding="utf-8")
                last_hb = now
            if now - last_metrics >= 60:
                _store_metrics(conn, ing)
                last_metrics = now
            if now - last_prune > 86400:
                ing.prune_archive()
                last_prune = now
            if now - last_backup > BACKUP_CHECK_EVERY_S:
                last_backup = now
                _daily_backup(paths, conn, cfg)
            if now - last_ytdlp >= 3600:            # reads one small file; the check itself runs on its own thread
                last_ytdlp = now
                try:
                    ytdlp.maybe_check(paths)
                except Exception:              # never stops tracking
                    log.exception("yt-dlp update check could not start")
            if idle_exit_minutes and not active and now - last_activity > idle_exit_minutes * 60:
                log.info("idle for %.0f minutes, exiting", idle_exit_minutes)
                break
            delay = cfg.ingest.poll_interval if active else IDLE_POLL_S
            if stop_event is not None:
                stop_event.wait(delay)
            else:
                time.sleep(delay)
        sync_stop.set()
        ing.run_once()
        _store_metrics(conn, ing)
        conn.close()
        log.info("daemon stopped")
        return 0
    finally:
        for p in (paths.daemon_pid, paths.stop_flag, paths.heartbeat):
            try:
                p.unlink()
            except OSError:
                pass
        lock.release()


def _daily_backup(paths: Paths, conn, cfg: Config) -> None:
    from . import backup       # imports this module

    try:
        made = backup.daily(paths, conn, cfg.backup.daily_keep)
        if made:
            log.info("daily backup: %s (%d bytes)", made["path"], made["bytes"])
    except Exception:          # a backup problem must never stop tracking
        log.exception("daily backup failed")


def _spool_has_files(paths: Paths) -> bool:
    try:
        with os.scandir(paths.spool) as it:
            return any(e.name.endswith(".jsonl") and e.is_file() for e in it)
    except OSError:
        return False


def _store_metrics(conn, ing: Ingestor) -> None:
    lat = sorted(ing.latencies)
    commits = sorted(ing.commit_durations)

    def pct(xs, q):
        return round(xs[min(len(xs) - 1, int(q * len(xs)))], 2) if xs else None

    usage = self_usage()
    data = {
        "at": int(time.time() * 1000),
        "events_applied": ing.events_applied,
        "duplicates_skipped": ing.duplicates_skipped,
        "errors": ing.errors,
        "latency_ms": {"n": len(lat), "p50": pct(lat, 0.5), "p95": pct(lat, 0.95), "max": lat[-1] if lat else None},
        "commit_ms": {"n": len(commits), "p50": pct(commits, 0.5), "p95": pct(commits, 0.95),
                      "max": round(commits[-1], 2) if commits else None},
        "process": usage,
        # (seconds since the player instance started, latency ms) for analysis
        "recent_samples": [[round(a, 2), round(b, 1)] for a, b in list(ing.latency_samples)[-400:]],
    }
    with transaction(conn):
        kv_set(conn, "daemon.metrics", json.dumps(data))


def is_running(paths: Paths) -> bool:
    return status(paths)["running"]


__all__ = ["run", "status", "start_detached", "request_stop", "restart_if_stale", "is_running", "pid_alive",
           "run_in_thread", "stop_inprocess"]
