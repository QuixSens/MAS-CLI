"""Launching the bundled mpv for `watch play` and `watch resume`."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

from . import daemon
from .paths import Paths
from .proc import run_foreground
from .sanitize import locator_kind


def encode_identity(ident: dict) -> str:
    raw = json.dumps(ident, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def mpv_env(paths: Paths) -> dict:
    env = os.environ.copy()
    tmp = paths.tmp / "mpv"
    tmp.mkdir(parents=True, exist_ok=True)
    env.update({"TMP": str(tmp), "TEMP": str(tmp), "XDG_CACHE_HOME": str(paths.cache)})
    return env


def mpv_command(paths: Paths, target: str, *, start: float | None = None, extra: list[str] | None = None,
                source: str = "cli") -> list[str]:
    # --idle=no: without a console mpv applies its "pseudo-gui" profile
    # (idle=once), and a file that fails to open would leave an empty player
    # window open instead of exiting with an error.
    cmd = [str(paths.mpv_exe), "--idle=no", f"--script-opts-append=watchtracker-source={source}"]
    if start and start > 0:
        cmd.append(f"--start={start:.3f}")
    cmd += list(extra or [])
    cmd += ["--", target]
    return cmd


def normalize_target(target: str) -> str:
    if locator_kind(target) == "file" and not target.lower().startswith("file://"):
        p = Path(target)
        if p.exists():
            return str(p.resolve())
    return target


DETACHED_FLAGS = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP


def spawn_detached(paths: Paths, target: str, *, start: float | None = None, extra: list[str] | None = None,
                   source: str = "cli", env_extra: dict | None = None) -> subprocess.Popen:
    """Start the bundled mpv in the background (it outlives the caller) and
    return the process. The caller has already checked `target`."""
    env = mpv_env(paths)
    env.update(env_extra or {})
    return subprocess.Popen(mpv_command(paths, target, start=start, extra=extra, source=source), env=env,
                            cwd=str(paths.root), creationflags=DETACHED_FLAGS,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def play(paths: Paths, target: str, *, start: float | None = None, extra: list[str] | None = None,
         detach: bool = False) -> int:
    if not paths.mpv_exe.exists():
        print("Bundled mpv is missing (vendor\\mpv\\mpv.exe). Run .\\Setup-WatchTracker.ps1.")
        return 2
    target = normalize_target(target)
    if locator_kind(target) == "file" and not Path(target).exists():
        print(f"File not found: {target}")
        return 2
    daemon.start_detached(paths)
    if detach:
        spawn_detached(paths, target, start=start, extra=extra)
        return 0
    cmd = mpv_command(paths, target, start=start, extra=extra)
    return run_foreground(cmd, env=mpv_env(paths), cwd=str(paths.root))
