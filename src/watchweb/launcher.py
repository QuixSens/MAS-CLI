"""Start / stop the website and open it in a browser (Start-Web.ps1, Stop-Web.ps1).

The browser is opened at http://127.0.0.1:<port>/launch?t=<token>, where the
token is single use and expires in two minutes; the page then holds an
HttpOnly session cookie. The token is fetched from the running server with the
launcher secret in data\\run\\web.json, so only a local process that can read
the project folder can open a session.

Edge (default): an InPrivate app window on the project-local profile in
data\\browser: its own profile folder name, no first-run or background mode,
and TMP/TEMP inside the project. Known side effect
(docs\\phase0\\EDGE-REGISTRY-RESIDUE.md): when the window is closed normally,
Edge briefly opens the user's own default Edge profile; InPrivate was seen to
do the same in Phase 0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from watchtracker.winproc import FileLock

NO_WINDOW = 0x08000000
DETACHED = 0x00000008 | 0x00000200


def _info(paths) -> dict | None:
    try:
        return json.loads((paths.run / "web.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _call(info: dict, path: str, timeout: float = 5.0) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{info['port']}{path}", data=b"{}", method="POST",
                                 headers={"X-WT-Launcher": info["launcher_secret"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 - loopback only
        return json.loads(r.read())


def running(paths) -> dict | None:
    if not FileLock(str(paths.run / "web.lock")).held_elsewhere():
        return None
    info = _info(paths)
    if not info:
        return None
    try:
        _call(info, "/_launcher/ping", 2.0)
        return info
    except (OSError, urllib.error.URLError, ValueError, KeyError):
        return None


def start_server(paths, root: Path, wait_s: float = 20.0) -> dict | None:
    info = running(paths)
    if info:
        return info
    exe = root / "vendor" / "python" / "pythonw.exe"
    if not exe.exists():
        exe = Path(sys.executable)
    tmp = root / "tmp" / "web"
    tmp.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"TMP": str(tmp), "TEMP": str(tmp), "PYTHONNOUSERSITE": "1",
                "PYTHONPYCACHEPREFIX": str(root / "cache" / "pycache")})
    subprocess.Popen([str(exe), "-s", "-E", str(root / "src" / "watchweb_main.py"), "serve"], cwd=str(root),
                     env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=DETACHED | NO_WINDOW, close_fds=True)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        info = running(paths)
        if info:
            return info
        time.sleep(0.2)
    return None


def find_edge() -> Path | None:
    candidates = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                    candidates.append(winreg.QueryValue(k, None))
            except OSError:
                pass
    except ImportError:
        pass
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for c in candidates:
        if c and os.path.isfile(c):
            return Path(c)
    return None


def edge_command(edge: Path, root: Path, url: str) -> list[str]:
    # InPrivate app window on the project-local profile (the user's choice, 2026-10-21).
    # InPrivate never stores the window's size, so without --start-maximized every
    # start opened Edge's default half-size app window.
    return [str(edge), f"--user-data-dir={root / 'data' / 'browser'}", "--profile-directory=WatchTracker",
            "--inprivate", f"--app={url}", "--start-maximized", "--no-first-run", "--no-default-browser-check",
            "--disable-background-mode"]


def open_browser(root: Path, url: str, mode: str = "edge") -> str:
    if mode == "none":
        return "none"
    if mode == "edge":
        edge = find_edge()
        if edge is not None:
            tmp = root / "tmp" / "browser"
            tmp.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "TMP": str(tmp), "TEMP": str(tmp)}
            subprocess.Popen(edge_command(edge, root, url), env=env, cwd=str(root), creationflags=DETACHED,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "edge"
    os.startfile(url)          # the default browser (its own profile, outside the project)
    return "default"


def start(paths, root: Path, browser: str = "edge") -> int:
    info = start_server(paths, root)
    if info is None:
        print("The website did not start; see logs\\web.log.")
        return 1
    token = _call(info, "/_launcher/token")["token"]
    url = f"http://127.0.0.1:{info['port']}/launch?t={token}"
    used = open_browser(root, url, browser)
    print(f"Matinee: http://127.0.0.1:{info['port']}/  (pid {info['pid']})")
    if used == "none":
        print(f"Open this link once to sign in (valid for 2 minutes, single use):\n  {url}")
    elif used == "default":
        print("Opened in your default browser.")
    return 0


def stop(paths, wait_s: float = 15.0) -> int:
    info = running(paths)
    if info is None:
        print("The website is not running.")
        return 0
    try:
        _call(info, "/_launcher/stop")
    except (OSError, urllib.error.URLError):
        pass
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if not FileLock(str(paths.run / "web.lock")).held_elsewhere():
            print("Website stopped. Anime it was playing closed too, with progress saved;\n"
                  "MovieBox and local-file players stay open and are still tracked.")
            return 0
        time.sleep(0.2)
    print("The website did not stop in time; see logs\\web.log.")
    return 1


def status(paths) -> int:
    info = running(paths)
    if info is None:
        print("The website is not running.")
        return 1
    print(f"Running: http://127.0.0.1:{info['port']}/  pid {info['pid']}, version {info.get('version')}")
    return 0
