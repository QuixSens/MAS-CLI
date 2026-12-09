"""Drive the bundled mpv with the wt-player UI over JSON IPC: send commands, read properties, grab window screenshots.

  from tests.mpvui.driver import Player
  with Player("tests/media/clip.mkv", size=(1280, 720)) as p:
      p.cmd("set", "pause", "yes"); p.shot("out.png")

Uses a scratch data dir (WATCHTRACKER_DATA_DIR) so the real player state and watch history are never touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# WT_TEST_MPV_DIR: a folder with its own mpv.exe, so the interface can be developed while the real player is in use
MPV_DIR = Path(os.environ.get("WT_TEST_MPV_DIR") or ROOT / "vendor" / "mpv")
MPV = MPV_DIR / "mpv.exe"
SRC_CFG = ROOT / "src" / "mpv" / "portable_config"
DST_CFG = MPV_DIR / "portable_config"


def sync_config():
    """What Setup-WatchTracker.ps1 does: copy src\mpv\portable_config over vendor\mpv\portable_config."""
    for f in SRC_CFG.rglob("*"):
        if f.is_file():
            t = DST_CFG / f.relative_to(SRC_CFG)
            t.parent.mkdir(parents=True, exist_ok=True)
            if not t.exists() or t.read_bytes() != f.read_bytes():
                shutil.copy2(f, t)


class Player:
    def __init__(self, media: str, size=(1280, 720), extra: list[str] | None = None, data_dir: Path | None = None,
                 opts: dict | None = None, geometry: str = "+60+60", log: bool = False, wait_playing: bool = True):
        sync_config()
        self.pipe = rf"\\.\pipe\wtui-{uuid.uuid4().hex[:8]}"
        self.data = data_dir or (ROOT / "tmp" / "ux" / "data")
        self.data.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "WATCHTRACKER_DATA_DIR": str(self.data), "WATCHTRACKER_AUTOSTART": "0",
               "WATCHTRACKER_SPOOL_DIR": str(self.data / "spool"), "WATCHTRACKER_LOG_DIR": str(self.data / "logs")}
        (self.data / "logs").mkdir(exist_ok=True)
        args = [str(MPV), "--idle=no", f"--input-ipc-server={self.pipe}", f"--geometry={geometry}", f"--autofit={size[0]}x{size[1]}",
                "--keep-open=no", "--no-terminal"]
        for k, v in (opts or {}).items():
            args.append(f"--script-opts-append={k}={v}")
        self.logfile = None
        if log:
            self.logfile = self.data / f"mpv-{uuid.uuid4().hex[:6]}.log"
            args.append(f"--log-file={self.logfile}")
        media_list = media if isinstance(media, (list, tuple)) else [media]
        args += list(extra or []) + ["--"] + [str(m) for m in media_list]
        self.proc = subprocess.Popen(args, env=env, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.f = None
        for _ in range(150):
            if self.proc.poll() is not None:
                raise RuntimeError(f"mpv exited early ({self.proc.returncode})")
            try:
                self.f = open(self.pipe, "r+b", buffering=0)
                break
            except OSError:
                time.sleep(0.1)
        if self.f is None:
            raise RuntimeError("mpv IPC pipe did not open")
        self._id = 0
        self.cmd("disable_event", "all")     # replies only: no reader thread (a pending read blocks writes on a sync pipe)
        if wait_playing:
            self.wait_prop("time-pos", lambda v: v is not None, 20)

    def ui_state(self) -> dict:
        """Ask wt-player to log its state and parse it back (needs log=True)."""
        import re
        self.cmd("script-message-to", "wt_player", "wt-state")
        time.sleep(0.4)
        text = Path(self.logfile).read_text("utf-8", errors="replace")
        out = {}
        seen = 0
        for line in text.splitlines()[::-1]:
            if "STATE " in line:
                out.update({k: v for k, v in re.findall(r"(\w+)=(\S+)", line.split("STATE ", 1)[1]) if k not in out})
                seen += 1
                if seen == 4:
                    break
        return out

    def lua_errors(self) -> list[str]:
        text = Path(self.logfile).read_text("utf-8", errors="replace")
        return [l for l in text.splitlines() if "[wt_player]" in l and ("[e]" in l or "[f]" in l or "stack traceback" in l)]

    def _readline(self) -> bytes:
        buf = b""
        while not buf.endswith(b"\n"):
            ch = self.f.read(1)
            if not ch:
                return b""
            buf += ch
        return buf

    def cmd(self, *args, timeout=10):
        self._id += 1
        rid = self._id
        self.f.write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
        while True:
            line = self._readline()
            if not line:
                raise RuntimeError("mpv closed the pipe")
            m = json.loads(line)
            if m.get("request_id") == rid:
                break
        if m.get("error") != "success":
            raise RuntimeError(f"{args}: {m.get('error')}")
        return m.get("data")

    def get(self, name):
        try:
            return self.cmd("get_property", name)
        except RuntimeError:
            return None

    def wait_prop(self, name, pred, timeout=10):
        end = time.time() + timeout
        v = None
        while time.time() < end:
            v = self.get(name)
            if pred(v):
                return v
            time.sleep(0.1)
        raise TimeoutError(f"{name} stayed {v!r}")

    def mouse(self, x, y, button=None):
        self.cmd("mouse", int(x), int(y))
        if button is not None:
            time.sleep(0.05)

    def click(self, x, y):
        """A real press+release at x,y through mpv's own input layer (hits the wt-player bindings)."""
        self.cmd("mouse", int(x), int(y), 0, "single")
        time.sleep(0.15)

    def key(self, name):
        self.cmd("keypress", name)
        time.sleep(0.12)

    def shot(self, path, settle=0.35):
        time.sleep(settle)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.cmd("screenshot-to-file", str(path), "window")
        return path

    def size(self):
        return self.get("osd-width"), self.get("osd-height")

    def close(self):
        try:
            self.cmd("quit", timeout=3)
        except Exception:
            pass
        try:
            self.proc.wait(5)
        except Exception:
            self.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
