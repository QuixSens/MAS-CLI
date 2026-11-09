"""Workspace-containment audit.

`watch audit baseline` records the current state of everything outside the
project folder that this project could conceivably change; `watch audit check`
compares against it after installation, playback and tests:

  * files modified since the baseline in the locations the bundled programs
    (mpv, fontconfig, yt-dlp, pip, cargo, anime-sh, MovieBox-TUI) would use by
    default, and a broad scan of %APPDATA% / %LOCALAPPDATA% / %TEMP% / the
    profile root, reported by folder so unrelated activity (browsers, IDEs) can
    be told apart from ours;
  * the user and machine PATH, HKCU Run keys, file associations for common
    video types, scheduled tasks and services, and PowerShell profiles.

It reports; it never deletes anything outside the project.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from .paths import Paths

VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".webm", ".m3u8")

# Default locations of the bundled programs' state. Anything here modified
# after the baseline is attributed to this project.
PROGRAM_DEFAULTS = [
    ("APPDATA", "mpv"), ("LOCALAPPDATA", "mpv"), ("LOCALAPPDATA", "fontconfig"),
    ("APPDATA", "yt-dlp"), ("LOCALAPPDATA", "yt-dlp"), ("LOCALAPPDATA", "pip"), ("APPDATA", "pip"),
    ("LOCALAPPDATA", "anime-sh"), ("APPDATA", "anime-sh"), ("LOCALAPPDATA", "moviebox-tui"),
    ("APPDATA", "moviebox-tui"), ("USERPROFILE", ".cargo"), ("USERPROFILE", ".rustup"),
    ("USERPROFILE", ".cache"), ("USERPROFILE", ".config"), ("USERPROFILE", ".local"),
    ("USERPROFILE", "Videos\\anime"), ("USERPROFILE", "Downloads"), ("LOCALAPPDATA", "uv"),
]
OUR_TEMP_HINTS = ("mpv", "moviebox", "anime", "watchtracker", "pip-", "cargo", "rustc", "fontconfig",
                  "yt-dlp", "wt-test", "_mei")


def _sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _reg_value(root, key, name):
    try:
        import winreg
        with winreg.OpenKey(root, key) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return None


def _reg_subkeys_values(root, key) -> dict:
    out = {}
    try:
        import winreg
        with winreg.OpenKey(root, key) as k:
            i = 0
            while True:
                try:
                    n, v, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                out[n] = str(v)
                i += 1
    except OSError:
        pass
    return out


def _registry_state() -> dict:
    import winreg
    hk, lm = winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE
    state = {
        "HKCU Environment PATH": _reg_value(hk, "Environment", "Path"),
        "HKLM Environment PATH": _reg_value(lm, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", "Path"),
        "HKCU Run": _reg_subkeys_values(hk, r"Software\Microsoft\Windows\CurrentVersion\Run"),
        "HKCU RunOnce": _reg_subkeys_values(hk, r"Software\Microsoft\Windows\CurrentVersion\RunOnce"),
    }
    for ext in VIDEO_EXTS:
        state[f"HKCU Classes {ext}"] = _reg_value(hk, rf"Software\Classes\{ext}", "")
        state[f"UserChoice {ext}"] = _reg_value(
            hk, rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{ext}\UserChoice", "ProgId")
    state["HKCU Classes mpv"] = _reg_value(hk, r"Software\Classes\Applications\mpv.exe\shell\open\command", "")
    return state


def _tasks() -> list[str]:
    try:
        out = subprocess.run(["schtasks", "/query", "/fo", "csv", "/nh"], capture_output=True, timeout=60,
                             creationflags=0x08000000).stdout.decode("utf-8", "replace")
        return sorted({line.split(",")[0].strip('"') for line in out.splitlines() if line.strip()})
    except (OSError, subprocess.TimeoutExpired):
        return []


def _services() -> list[str]:
    try:
        out = subprocess.run(["sc", "query", "type=", "service", "state=", "all"], capture_output=True, timeout=60,
                             creationflags=0x08000000).stdout.decode("utf-8", "replace")
        return sorted({l.split(":", 1)[1].strip() for l in out.splitlines() if l.startswith("SERVICE_NAME")})
    except (OSError, subprocess.TimeoutExpired):
        return []


def _profiles() -> dict:
    docs = Path(os.environ.get("USERPROFILE", "")) / "Documents"
    out = {}
    for p in (docs / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1",
              docs / "WindowsPowerShell" / "profile.ps1",
              docs / "PowerShell" / "Microsoft.PowerShell_profile.ps1",
              docs / "PowerShell" / "profile.ps1"):
        out[str(p)] = _sha(p) if p.exists() else None
    return out


def baseline(paths: Paths) -> Path:
    state = {
        "taken_at": time.time(),
        "taken_at_iso": time.strftime("%Y-%m-%d %H:%M:%S"),
        "registry": _registry_state(),
        "scheduled_tasks": _tasks(),
        "services": _services(),
        "powershell_profiles": _profiles(),
        "program_default_dirs": {f"{v}\\{s}": os.path.exists(os.path.join(os.environ.get(v, ""), s))
                                 for v, s in PROGRAM_DEFAULTS},
    }
    out = paths.data / "audit" / "baseline.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return out


def _modified_since(root: Path, since: float, max_depth: int, limit: int = 2000) -> list[tuple[str, float]]:
    found = []

    def walk(d: Path, depth: int):
        if len(found) >= limit:
            return
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            if depth < max_depth:
                                walk(Path(e.path), depth + 1)
                        else:
                            mt = e.stat(follow_symlinks=False).st_mtime
                            if mt >= since:
                                found.append((e.path, mt))
                    except OSError:
                        continue
        except OSError:
            return

    walk(root, 0)
    return found


def check(paths: Paths, since: float | None = None) -> dict:
    bfile = paths.data / "audit" / "baseline.json"
    base = json.loads(bfile.read_text(encoding="utf-8")) if bfile.exists() else None
    if since is None:
        if base is None:
            raise FileNotFoundError("no baseline; run `watch audit baseline` first or pass --since")
        since = base["taken_at"]
    report = {"since": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since)), "findings": [], "noise": {}}

    # 1. program default locations: anything modified there is ours to explain
    for var, sub in PROGRAM_DEFAULTS:
        p = Path(os.environ.get(var, "")) / sub
        if not p.exists():
            continue
        depth = 1 if sub in ("Downloads", ".cache", ".config", ".local") else 6
        hits = _modified_since(p, since, depth)
        if sub in (".cache", ".config", ".local", "Downloads"):
            hits = [h for h in hits if any(k in h[0].lower() for k in OUR_TEMP_HINTS)] or []
        if hits:
            report["findings"].append({"where": str(p), "files": [h[0] for h in hits[:20]], "count": len(hits)})
        if base and not base["program_default_dirs"].get(f"{var}\\{sub}", True):
            report["findings"].append({"where": str(p), "created": True})

    # 2. temp: files whose names point at the bundled programs
    tmp = Path(os.environ.get("TEMP", ""))
    hits = [h for h in _modified_since(tmp, since, 1)
            if any(k in os.path.basename(h[0]).lower() for k in OUR_TEMP_HINTS)
            and "claude" not in h[0].lower()]
    if hits:
        report["findings"].append({"where": str(tmp), "files": [h[0] for h in hits[:20]], "count": len(hits)})

    # 3. broad scan, grouped, for human review (other software is active too)
    for var in ("APPDATA", "LOCALAPPDATA"):
        root = Path(os.environ.get(var, ""))
        groups: dict[str, int] = {}
        for f, _ in _modified_since(root, since, 3, limit=20000):
            top = Path(f).relative_to(root).parts[0]
            groups[top] = groups.get(top, 0) + 1
        report["noise"][var] = dict(sorted(groups.items(), key=lambda x: -x[1]))

    # 4. system integration points
    if base:
        now_reg = _registry_state()
        for k, v in base["registry"].items():
            if now_reg.get(k) != v:
                report["findings"].append({"registry": k, "before": v, "after": now_reg.get(k)})
        new_tasks = sorted(set(_tasks()) - set(base["scheduled_tasks"]))
        if new_tasks:
            report["findings"].append({"scheduled_tasks_added": new_tasks})
        new_services = sorted(set(_services()) - set(base["services"]))
        if new_services:
            report["findings"].append({"services_added": new_services})
        prof = _profiles()
        for k, v in base["powershell_profiles"].items():
            if prof.get(k) != v:
                report["findings"].append({"powershell_profile_changed": k})
    report["contained"] = not report["findings"]
    return report
