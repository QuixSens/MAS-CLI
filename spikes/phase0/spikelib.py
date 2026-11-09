"""Shared helpers for the Phase 0 spike drivers (test code, not product code).

Every spike runs against scratch state under spikes\\phase0\\state\\<run>, never
the real data\\watch.db or the apps' real stores: the tracker honours
WATCHTRACKER_DATA_DIR / WATCHTRACKER_SPOOL_DIR, the same isolation the test suite
uses (tests\\helpers.py).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SPIKE = Path(__file__).resolve().parent
ROOT = SPIKE.parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

NO_WINDOW = 0x08000000


def new_run_dir(name: str) -> Path:
    d = SPIKE / "state" / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Log:
    """Prints and keeps a JSON-lines record of everything a spike observed."""

    def __init__(self, path: Path):
        self.path = path
        self.fh = open(path, "a", encoding="utf-8")

    def __call__(self, what: str, **data):
        rec = {"t": round(time.time(), 3), "what": what, **data}
        self.fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        self.fh.flush()
        brief = json.dumps(data, ensure_ascii=False, default=str)
        print(f"[{time.strftime('%H:%M:%S')}] {what} {brief[:600]}", flush=True)


class MpvPipe:
    """Acts as the viewer over mpv's JSON IPC (pause/quit/mute), like tests\\helpers.Mpv.
    The tracker never uses IPC; this only controls the player."""

    def __init__(self, pipe: str, timeout: float = 30.0):
        deadline = time.time() + timeout
        self.fh = None
        while time.time() < deadline:
            try:
                self.fh = open(pipe, "r+b", buffering=0)
                break
            except OSError:
                time.sleep(0.1)
        if self.fh is None:
            raise TimeoutError(f"mpv IPC {pipe} did not come up")
        self._rid = 0
        self.command("disable_event", "all")

    def _readline(self) -> bytes:
        buf = b""
        while not buf.endswith(b"\n"):
            ch = self.fh.read(1)
            if not ch:
                return b""
            buf += ch
        return buf

    def command(self, *cmd):
        self._rid += 1
        rid = self._rid
        try:
            self.fh.write((json.dumps({"command": list(cmd), "request_id": rid}) + "\n").encode())
            while True:
                line = self._readline()
                if not line:
                    return None
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("request_id") == rid:
                    return msg.get("data") if msg.get("error") == "success" else None
        except (OSError, ValueError):
            return None

    def get(self, prop):
        return self.command("get_property", prop)

    def quit(self):
        self.command("quit")
        try:
            self.fh.close()
        except OSError:
            pass


def pid_alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True,
                         creationflags=NO_WINDOW).stdout.decode("utf-8", "replace")
    return f'"{pid}"' in out


def wait_pid_exit(pid: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.25)
    return False


def ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def sessions(db: Path, key_prefix: str) -> list[dict]:
    with ro(db) as c:
        rows = c.execute(
            "SELECT s.id, s.source_app, s.launcher, s.state, s.end_reason, s.start_position, s.last_position,"
            " s.duration, s.active_seconds, s.media_seconds, s.seek_count, s.completed, s.is_rewatch,"
            " s.started_at, s.last_position_at, s.cp_count, s.cp_gap_max_ms, m.id AS media_id, m.identity_key, m.kind, m.category, m.title,"
            " m.parent_id FROM playback_session s JOIN media m ON m.id = s.media_id"
            " WHERE m.identity_key LIKE ? ORDER BY s.started_at", (key_prefix + "%",)).fetchall()
    return [dict(r) for r in rows]


def media_progress(db: Path, key: str) -> dict | None:
    with ro(db) as c:
        r = c.execute("SELECT m.id, m.identity_key, m.kind, m.title, mp.* FROM media m"
                      " LEFT JOIN media_progress mp ON mp.media_id = m.id WHERE m.identity_key = ?",
                      (key,)).fetchone()
    return dict(r) if r else None


def counts(db: Path) -> dict:
    with ro(db) as c:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("media", "playback_session", "completion", "imported_progress", "ingest_error",
                          "player_instance")}
