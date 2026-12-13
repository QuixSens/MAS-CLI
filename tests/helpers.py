"""Shared test helpers: paths, generated test media, isolated tracker
environments, and an mpv JSON-IPC driver used only to *control* the player
(pause, seek, quit) the way a person would. The tracker itself never uses IPC.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from watchtracker.config import Config  # noqa: E402
from watchtracker.db import open_db  # noqa: E402
from watchtracker.ingest import Ingestor  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402

MPV = ROOT / "vendor" / "mpv" / "mpv.exe"
MPV_COM = ROOT / "vendor" / "mpv" / "mpv.com"
FFMPEG = ROOT / "vendor" / "ffmpeg" / "ffmpeg.exe"
MEDIA = ROOT / "tests" / "media"
TEST_TMP = ROOT / "tmp" / "tests"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def make_media(name: str, seconds: float, *, audio: bool = True) -> Path:
    """Generate (once) a small H.264 test video with a keyframe every second."""
    MEDIA.mkdir(parents=True, exist_ok=True)
    out = MEDIA / name
    if out.exists() and out.stat().st_size > 0:
        return out
    if not FFMPEG.exists():
        raise RuntimeError("vendor\\ffmpeg\\ffmpeg.exe is missing (Setup-WatchTracker.ps1 -Groups ffmpeg)")
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    cmd = [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=10:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=22050:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-g", "10", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "32k", "-shortest"]
    cmd += [str(tmp)]
    subprocess.run(cmd, check=True, creationflags=NO_WINDOW)
    os.replace(tmp, out)
    return out


class TestPaths(Paths):
    """The real project, but a download started by a test never lands in the viewer's downloads folder."""

    @property
    def downloads(self) -> Path:
        return self.data / "downloads"


class TrackerEnv:
    """An isolated data directory (database + spool) inside ROOT\\tmp\\tests."""

    def __init__(self, name: str, cfg: Config | None = None):
        self.dir = TEST_TMP / f"{name}-{uuid.uuid4().hex[:8]}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.paths = TestPaths(root=ROOT, data=self.dir / "data")
        self.paths.data.mkdir(parents=True, exist_ok=True)
        self.paths.spool.mkdir(parents=True, exist_ok=True)
        self.paths.run.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg or Config()
        self.conn = open_db(self.paths.db)
        self.ingestor = Ingestor(self.conn, self.paths, self.cfg)

    def env(self, **extra) -> dict:
        e = os.environ.copy()
        e.update({"WATCHTRACKER_SPOOL_DIR": str(self.paths.spool), "WATCHTRACKER_AUTOSTART": "0",
                  "WATCHTRACKER_TEST_HEADLESS": "1", "TMP": str(self.dir), "TEMP": str(self.dir)})
        e.update({k: str(v) for k, v in extra.items()})
        return e

    def ingest(self) -> int:
        return self.ingestor.run_once()

    def one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def all(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def close(self, keep: bool = False):
        self.conn.close()
        if not keep:
            shutil.rmtree(self.dir, ignore_errors=True)


class Mpv:
    """The bundled mpv, launched like a user would, plus a private IPC pipe so
    the test can act as the viewer."""

    def __init__(self, target, env: dict, *, extra=None, exe: Path = MPV, ipc: bool = True):
        self.pipe = rf"\\.\pipe\wt-test-{uuid.uuid4().hex[:12]}"
        args = [str(exe)]
        if ipc:
            args.append(f"--input-ipc-server={self.pipe}")
        args += list(extra or [])
        args += ["--", str(target)]
        self.proc = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self._fh = None
        self._rid = 0
        if ipc:
            self._connect()

    def _connect(self, timeout=15.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"mpv exited early ({self.proc.returncode})")
            try:
                self._fh = open(self.pipe, "r+b", buffering=0)
                break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("mpv IPC did not come up")
        # Only replies from now on, so request/response needs no reader thread
        # (a pending read on a synchronous pipe handle would block writes).
        self.command("disable_event", "all")

    def _readline(self) -> bytes:
        buf = b""
        while not buf.endswith(b"\n"):
            ch = self._fh.read(1)
            if not ch:
                return b""
            buf += ch
        return buf

    def command(self, *cmd, timeout=5.0):
        self._rid += 1
        rid = self._rid
        try:
            self._fh.write((json.dumps({"command": list(cmd), "request_id": rid}) + "\n").encode())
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
        except (OSError, ValueError, AttributeError):
            return None

    def get(self, prop):
        return self.command("get_property", prop)

    def set(self, prop, value):
        return self.command("set_property", prop, value)

    def pos(self):
        return self.get("time-pos")

    def wait_pos(self, target: float, timeout: float = 60.0) -> float:
        deadline = time.time() + timeout
        while time.time() < deadline:
            p = self.pos()
            if p is not None and p >= target:
                return p
            if self.proc.poll() is not None:
                raise RuntimeError("mpv exited before reaching the position")
            time.sleep(0.02)
        raise TimeoutError(f"position {target} not reached")

    def wait_playing(self, timeout=15.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.pos() is not None:
                return
            time.sleep(0.05)
        raise TimeoutError("playback did not start")

    def seek(self, pos: float):
        self.command("seek", pos, "absolute+exact")
        time.sleep(0.15)

    def quit(self, timeout=15.0):
        self.command("quit", timeout=1.0)
        return self.wait(timeout)

    def kill(self):
        subprocess.run(["taskkill", "/F", "/PID", str(self.proc.pid)], capture_output=True,
                       creationflags=NO_WINDOW)
        return self.wait(10)

    def wait(self, timeout=60.0):
        try:
            return self.proc.wait(timeout)
        finally:
            if self._fh:
                try:
                    self._fh.close()
                except OSError:
                    pass


def kill_test_players() -> None:
    """Close any mpv a failed test left open. Only test players match: their command lines
    name a scratch folder or a test pipe, and a player you opened yourself has neither."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name='mpv.exe'\" | "
              "Where-Object { $_.CommandLine -match 'tmp[\\/]tests|watchweb-test-' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, creationflags=NO_WINDOW)


def approx(test, value, expected, tol, msg=""):
    test.assertIsNotNone(value, msg)
    test.assertLessEqual(abs(value - expected), tol, f"{msg}: {value} not within {tol} of {expected}")
