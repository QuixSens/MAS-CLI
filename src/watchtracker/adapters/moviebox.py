"""MovieBox-TUI adapter.

MovieBox-TUI needs no change to report identity: it already launches mpv with
--script-opts=moviebox-provider/subject_id/season/episode/state_file, and the
tracker's mpv script reads those options. Its own Lua tracker keeps running
and keeps feeding MovieBox's own history; that is MovieBox's native store, not
a second canonical writer.

State locations are redirected with MovieBox's own variables
(MOVIEBOX_CONFIG_DIR / _DATA_DIR / _CACHE_DIR) plus MOVIEBOX_LOG_DIR, which the
integration patch adds (upstream always logged to %LOCALAPPDATA% on Windows).

Write-back uses MovieBox's documented inbox: JSON files in <data>\\playback\\
are applied to history.json at its next start and then deleted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .. import identity as ident_mod
from .. import progress
from .. import works as works_mod
from ..library import removed_at
from ..config import Config
from ..db import now_ms, transaction
from ..paths import Paths
from ..proc import run_foreground
from . import SAME_OBSERVATION_MARGIN_MS

APP = "moviebox"


def config_dir(paths: Paths) -> Path:
    return paths.apps_state / "moviebox" / "config"


def data_dir(paths: Paths) -> Path:
    return paths.apps_state / "moviebox" / "data"


def history_path(paths: Paths) -> Path:
    return data_dir(paths) / "history.json"


def inbox_dir(paths: Paths) -> Path:
    return data_dir(paths) / "playback"


# The hub sites move to a new domain every few weeks and the bridge's built-in ones go stale: on 2026-11-06
# all four were dead, so search still answered from cached indexes while every release list came back empty.
# Their current domains come from phisher98's list (also behind CloudStream's providers); an explicit
# MOVIEBOX_<SITE>_URL in the environment still wins.
HUB_DOMAINS_URL = "https://raw.githubusercontent.com/phisher98/TVVVV/refs/heads/main/domains.json"
HUB_DOMAINS_MAX_AGE_S = 12 * 3600
# variable -> (key in that list, word the host must contain: a list entry can't send the bridge elsewhere)
HUB_SITES = {
    "MOVIEBOX_FOURKHDHUB_URL": ("4khdhub", "4khdhub"),
    "MOVIEBOX_HDHUB4U_URL": ("HDHUB4u", "hdhub4u"),
    "MOVIEBOX_MOVIESDRIVE_URL": ("moviesdrive", "moviesdrive"),
    "MOVIEBOX_MOVIES4U_URL": ("movies4u", "movies4u"),
    "MOVIEBOX_DUDEFILMS_URL": ("dudefilms", "dudefilms"),
    "MOVIEBOX_KMMOVIES_URL": ("kmmovies", "kmmovies"),
}


def hub_domains_path(paths: Paths) -> Path:
    return paths.cache / "moviebox" / "hub-domains.json"


def hub_urls_from(raw) -> dict:
    """The usable entries of a domain list, as {MOVIEBOX_<SITE>_URL: "https://host/"}."""
    from urllib.parse import urlsplit
    out = {}
    if not isinstance(raw, dict):
        return out
    for var, (key, word) in HUB_SITES.items():
        value = raw.get(key, raw.get(var))
        if not isinstance(value, str):
            continue
        try:
            u = urlsplit(value.strip())
            host, port = (u.hostname or "").lower(), u.port
        except ValueError:
            continue
        if u.scheme == "https" and word in host and port is None and not u.username and \
                re.fullmatch(r"[a-z0-9.-]+", host):
            out[var] = f"https://{host}/"
    return out


def hub_urls(paths: Paths) -> dict:
    """The cached current hub-site domains (no network; see refresh_hub_domains)."""
    try:
        return hub_urls_from(json.loads(hub_domains_path(paths).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def refresh_hub_domains(paths: Paths, timeout: float = 5.0) -> bool:
    """Fetch the current domain list when the cached one is older than 12 h. A failure keeps the old one.
    Called where the bridge or TUI starts, never from child_env (tests build environments offline)."""
    import urllib.request
    target = hub_domains_path(paths)
    try:
        if time.time() - target.stat().st_mtime < HUB_DOMAINS_MAX_AGE_S:
            return False
    except OSError:
        pass
    try:
        req = urllib.request.Request(HUB_DOMAINS_URL, headers={"User-Agent": "watch-tracker"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            urls = hub_urls_from(json.loads(resp.read(200_000).decode("utf-8")))
    except (OSError, ValueError):
        return False
    if not urls:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(urls, indent=1), encoding="utf-8")
    os.replace(tmp, target)
    return True


def child_env(paths: Paths) -> dict:
    env = os.environ.copy()
    for var, url in hub_urls(paths).items():
        env.setdefault(var, url)
    tmp = paths.tmp / "moviebox"
    tmp.mkdir(parents=True, exist_ok=True)
    env.update({
        "MOVIEBOX_CONFIG_DIR": str(config_dir(paths)),
        "MOVIEBOX_DATA_DIR": str(data_dir(paths)),
        "MOVIEBOX_CACHE_DIR": str(paths.cache / "moviebox"),
        "MOVIEBOX_LOG_DIR": str(paths.logs / "moviebox"),
        "MOVIEBOX_MPV_PATH": str(paths.mpv_exe),
        "MOVIEBOX_PLAYER": "mpv",
        "TMP": str(tmp), "TEMP": str(tmp),
        "XDG_CACHE_HOME": str(paths.cache),
        "PATH": os.pathsep.join([str(paths.mpv_dir), env.get("PATH", "")]),
    })
    return env


def seed_config(paths: Paths) -> dict:
    """Create MovieBox's config on first use and keep the settings the
    integration depends on. Other settings are the user's and are preserved."""
    cfg_path = config_dir(paths) / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if cfg_path.exists():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    changed = {}
    # The self-updater would replace the patched, locally built binary.
    if data.get("auto_update") is not False:
        data["auto_update"] = False
        changed["auto_update"] = False
    if not data.get("default_player"):
        data["default_player"] = "mpv"
        changed["default_player"] = "mpv"
    if not data.get("download_dir"):
        data["download_dir"] = str(paths.downloads / "moviebox")
        changed["download_dir"] = data["download_dir"]
    if changed:
        tmp = cfg_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, cfg_path)
    return changed


def _load_history(paths: Paths) -> dict:
    p = history_path(paths)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _ident(item: dict) -> dict:
    return {
        "src": APP, "provider": item.get("provider") or "moviebox",
        "subject_id": str(item.get("subject_id") or ""),
        "season": int(item.get("season") or 0), "episode": int(item.get("episode") or 0),
        "title": item.get("title"), "stype": item.get("stype"),
        "release_year": item.get("release_year"),
    }


def import_history(conn, paths: Paths, cfg: Config) -> dict:
    hist = _load_history(paths)
    report = {"history_items": 0, "imported": 0, "skipped_older_or_same": 0}
    recent = hist.get("recent") or []
    if not recent:
        report["note"] = "no MovieBox history yet"
        return report
    with transaction(conn):
        for item in recent:
            if not item.get("subject_id"):
                continue
            report["history_items"] += 1
            mid = ident_mod.resolve_moviebox(conn, _ident(item))
            app_ts = int(item.get("timestamp") or 0) * 1000
            if not app_ts:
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
            key = (f"{APP}:{item.get('provider')}:{item.get('subject_id')}:{item.get('season')}:"
                   f"{item.get('episode')}:{item.get('timestamp')}")
            cur = conn.execute(
                "INSERT OR IGNORE INTO imported_progress(media_id, source, import_key, position, duration,"
                " completed, observed_at, imported_at) VALUES (?,?,?,?,?,?,?,?)",
                (mid, APP, key, float(item.get("progress_seconds") or 0),
                 float(item["duration_seconds"]) if item.get("duration_seconds") else None,
                 int(bool(item.get("completed"))), app_ts, now_ms()))
            if cur.rowcount:
                report["imported"] += 1
                progress.recompute(conn, mid, cfg)
        works_mod.sync(conn)                       # titles first seen in the app's history
        conn.execute("INSERT INTO app_sync_log(app, direction, item_key, detail, at) VALUES (?,?,?,?,?)",
                     (APP, "import", "*", str(report), now_ms()))
    return report


def _sanitize_component(value: str) -> str:
    """Same rule as MovieBox's tracker::sanitize_component, so the inbox file
    name matches the one MovieBox's own tracker would use."""
    out = []
    for ch in value[:120]:
        if ord(ch) < 32 or ch in '/\\:*?"<>| ':
            out.append("_")
        else:
            out.append(ch)
    s = "".join(out).strip("._ ")
    return s or "unknown"


def _key_parts(identity_key: str):
    m = re.match(r"^moviebox:([^:]+):(.+?)(?::s(\d+)e(\d+))?$", identity_key)
    if not m:
        return None
    return m.group(1), m.group(2), int(m.group(3) or 0), int(m.group(4) or 0)


def sync_back(conn, paths: Paths, cfg: Config, *, dry_run: bool = False) -> dict:
    report = {"candidates": 0, "updated": 0, "skipped_app_newer": 0, "skipped_pending": 0,
              "skipped_not_in_app": 0, "dry_run": dry_run, "items": []}
    hist = _load_history(paths)
    recent = hist.get("recent") or []
    if not recent:
        report["note"] = "no MovieBox history yet"
        return report
    rows = conn.execute(
        "SELECT m.id, m.identity_key, m.kind, m.title, mp.* FROM media m"
        " JOIN media_progress mp ON mp.media_id = m.id"
        " WHERE m.identity_key LIKE 'moviebox:%' AND m.kind IN ('movie','episode')"
        " AND m.merged_into IS NULL AND mp.resume_at IS NOT NULL").fetchall()
    inbox = inbox_dir(paths)
    for r in rows:
        parts = _key_parts(r["identity_key"])
        if parts is None or (r["resume_source"] or "").startswith(f"import:{APP}"):
            continue
        provider, subject, season, episode = parts
        report["candidates"] += 1
        item = next((i for i in recent
                     if str(i.get("subject_id")) == subject
                     and str(i.get("provider", "")).lower() == provider
                     and int(i.get("season") or 0) == season and int(i.get("episode") or 0) == episode),
                    None)
        if item is None:
            report["skipped_not_in_app"] += 1
            continue
        if int(item.get("timestamp") or 0) * 1000 >= r["resume_at"] - 1000:
            report["skipped_app_newer"] += 1
            continue
        pos = int(round(r["resume_position"] or 0))
        completed = bool(r["latest_completed"])
        if int(item.get("progress_seconds") or 0) == pos and bool(item.get("completed")) == completed:
            continue
        fname = (f"{_sanitize_component(item.get('provider') or provider)}_{_sanitize_component(subject)}"
                 f"_{season}_{episode}.json")
        target = inbox / fname
        if target.exists():
            report["skipped_pending"] += 1    # MovieBox has unapplied state of its own
            continue
        state = {
            "provider": item.get("provider") or provider, "subject_id": subject,
            "season": season, "episode": episode,
            "progress_seconds": pos,
            "duration_seconds": int(round(r["duration"])) if r["duration"] else item.get("duration_seconds"),
            "completed": completed, "timestamp": int(r["resume_at"] // 1000),
            "title": item.get("title") or r["title"], "cover_url": item.get("cover_url"),
            "stype": item.get("stype"), "release_year": item.get("release_year") or "",
            "stream_filename": item.get("stream_filename"),
        }
        report["items"].append(f"{item.get('title')} s{season}e{episode} -> {pos}s"
                               f"{' (completed)' if completed else ''}")
        if dry_run:
            continue
        inbox.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, target)
        report["updated"] += 1
        with transaction(conn):
            conn.execute("INSERT INTO app_sync_log(app, direction, item_key, detail, at) VALUES (?,?,?,?,?)",
                         (APP, "write", r["identity_key"], f"position={pos} completed={completed}", now_ms()))
    return report


def launch(paths: Paths, args: list[str]) -> int:
    if not paths.moviebox_exe.exists():
        print("MovieBox-TUI is not built (build\\moviebox\\moviebox-tui.exe). Run .\\Setup-WatchTracker.ps1.")
        return 2
    seed_config(paths)
    refresh_hub_domains(paths)
    return run_foreground([str(paths.moviebox_exe), *args], env=child_env(paths), cwd=str(paths.root))


def is_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq moviebox-tui.exe", "/NH"], capture_output=True,
                             timeout=20, creationflags=0x08000000).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return True   # cannot tell: behave as if it were running
    return "moviebox-tui.exe" in out.lower()


def forget(paths: Paths, provider: str, subject_id: str, season: int | None = None,
           episode: int | None = None) -> dict:
    """Remove a title (or one episode) from MovieBox's own history.json.
    Only while MovieBox is closed - it rewrites that file itself. A copy of the
    previous file is kept in data\backups."""
    # Canonical progress still waiting for MovieBox's next start would put the title back there.
    prefix = f"{_sanitize_component(provider)}_{_sanitize_component(subject_id)}_".lower()
    exact = f"{prefix}{season}_{episode}.json" if episode is not None else None
    dropped = 0
    inbox = inbox_dir(paths)
    for f in inbox.glob("*.json") if inbox.is_dir() else []:
        n = f.name.lower()
        if (n == exact) if exact else (n.startswith(prefix) and re.fullmatch(r"\d+_\d+\.json", n[len(prefix):])):
            try:
                f.unlink()
                dropped += 1
            except OSError:
                pass
    hist_path = history_path(paths)
    if not hist_path.exists():
        return {"removed": 0, "inbox_removed": dropped, "note": "no MovieBox history"}
    if is_running():
        return {"removed": 0, "inbox_removed": dropped,
                "note": "MovieBox is running; its own list keeps the title until you remove it there (the tracker ignores it)"}
    data = json.loads(hist_path.read_text(encoding="utf-8"))

    def match(item) -> bool:
        if str(item.get("subject_id")) != str(subject_id) or str(item.get("provider", "")).lower() != provider.lower():
            return False
        if episode is None:
            return True
        return int(item.get("season") or 0) == season and int(item.get("episode") or 0) == episode

    recent = data.get("recent") or []
    kept = [i for i in recent if not match(i)]
    prefix = f"{provider.lower()}::{subject_id}::"
    watched = data.get("watched") or []
    if episode is None:
        kept_watched = [k for k in watched if not str(k).lower().startswith(prefix)]
    else:
        kept_watched = [k for k in watched if str(k).lower() != f"{prefix}{season}::{episode}"]
    removed = len(recent) - len(kept)
    if removed or len(kept_watched) != len(watched):
        paths.backups.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(hist_path, paths.backups / f"moviebox-history-{stamp}.json")
        data["recent"], data["watched"] = kept, kept_watched
        tmp = hist_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, hist_path)
    return {"removed": removed, "watched_marks_removed": len(watched) - len(kept_watched), "inbox_removed": dropped}
