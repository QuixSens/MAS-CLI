"""`watch doctor`: verifies the installation end to end.

Besides static checks it runs the bundled mpv headless on a generated test
source with its normal configuration, and inspects what the tracker script
actually wrote: that mpv loaded the project's config, that events were
captured with a unique instance id, and the real checkpoint interval.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

from . import daemon
from .adapters import anime_sh as anime_adapter
from .adapters import moviebox as moviebox_adapter
from .config import Config, load_config
from .db import integrity_report, kv_get
from .paths import Paths
from .sanitize import redact_text

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


class Report:
    def __init__(self):
        self.items: list[dict] = []

    def add(self, status: str, name: str, detail: str = "", **data):
        self.items.append({"status": status, "check": name, "detail": redact_text(detail), **data})

    @property
    def failed(self) -> bool:
        return any(i["status"] == FAIL for i in self.items)


def _run(cmd, timeout=60, env=None):
    p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def check_mpv(paths: Paths, rep: Report, deep: bool = True) -> None:
    exe = paths.mpv_exe
    if not exe.exists():
        rep.add(FAIL, "mpv executable", f"{exe} missing; run Setup-WatchTracker.ps1")
        return
    code, out, _ = _run([str(exe), "--no-config", "--version"], timeout=30)
    if code != 0:
        rep.add(FAIL, "mpv executable", f"exited with {code}")
        return
    first = out.splitlines()[0].split(" Copyright")[0] if out else str(exe)
    rep.add(OK, "mpv executable", f"{first} ({exe})", path=str(exe))
    cfg_dir = paths.mpv_portable_config
    for rel in ("mpv.conf", "scripts/watchtracker.lua", "script-opts/watchtracker.conf",
                "scripts/wt-player/main.lua", "scripts/wt-player/ass.lua", "scripts/wt-player/icons.lua",
                "scripts/wt-player/sound.lua", "scripts/wt-player/nav.lua", "scripts/wt-player/thumbs.lua",
                "scripts/wt-player/diag.lua"):
        src, dst = paths.mpv_config_source / rel, cfg_dir / rel
        if not dst.exists():
            rep.add(FAIL, f"mpv config {rel}", "missing from vendor\\mpv\\portable_config; run setup")
        elif src.exists() and src.read_bytes() != dst.read_bytes():
            rep.add(WARN, f"mpv config {rel}", "differs from src\\mpv (re-run setup to update)")
    fonts = paths.mpv_dir / "mpv" / "fonts.conf"
    if fonts.exists():
        text = fonts.read_text(encoding="utf-8", errors="ignore")
        if "LOCAL_APPDATA_FONTCONFIG_CACHE</cachedir>" in text:
            rep.add(FAIL, "fontconfig cache location", "fonts.conf still caches under %LOCALAPPDATA%; run setup")
        else:
            rep.add(OK, "fontconfig cache location", "cache\\fontconfig")
    for item in ("mpv-register.bat", "installer", "updater.bat"):
        if (paths.mpv_dir / item).exists():
            rep.add(WARN, "mpv registration scripts", f"vendor\\mpv\\{item} present (setup quarantines it)")
    # The player's own diagnostics (scripts\wt-player\diag.lua): refused commands, Lua errors, rejected audio filters.
    plog = paths.root / "logs" / "mpv" / "wt-player.log"
    if plog.exists():
        lines = plog.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
        errs = [l for l in lines if "  error  " in l]
        warns = [l for l in lines if "  warn   " in l]
        if errs:
            rep.add(WARN, "player diagnostics", f"{len(errs)} Lua error(s) in logs/mpv/wt-player.log, latest: {errs[-1][:200]}")
        elif warns:
            rep.add(WARN, "player diagnostics", f"{len(warns)} warning(s) in logs/mpv/wt-player.log, latest: {warns[-1][:200]}")
        else:
            rep.add(OK, "player diagnostics", "no player errors or warnings in logs/mpv/wt-player.log")
    else:
        rep.add(OK, "player diagnostics", "no player log yet (written by the first playback)")
    if not deep:
        return

    # Headless run through the real configuration and script.
    work = Path(tempfile.mkdtemp(prefix="doctor-", dir=str(paths.tmp)))
    spool = work / "spool"
    spool.mkdir()
    log = work / "mpv.log"
    cmd = [str(paths.mpv_dir / "mpv.com"), "--vo=null", "--ao=null", "--msg-level=all=v",
           f"--log-file={log}",
           f"--script-opts-append=watchtracker-spool_dir={spool}",
           "--script-opts-append=watchtracker-autostart=no",
           "av://lavfi:testsrc=duration=4:size=64x48:rate=10"]
    try:
        code, out, err = _run(cmd, timeout=60)
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else out + err
        m = re.findall(r"(?i)(?:Reading|Loading) config file\s+(.+)", text)
        loaded = [x.strip() for x in m]
        portable = str(cfg_dir).lower().replace("\\", "/")
        if any(portable in x.lower().replace("\\", "/") for x in loaded):
            rep.add(OK, "mpv uses project config", "loaded " + ", ".join(Path(x).name for x in loaded))
        else:
            rep.add(FAIL, "mpv uses project config", "portable_config/mpv.conf was not reported as loaded")
        appdata_mpv = (os.environ.get("APPDATA", "") + "\\mpv").lower().replace("\\", "/")
        if appdata_mpv and appdata_mpv in text.lower().replace("\\", "/"):
            rep.add(FAIL, "mpv ignores %APPDATA%\\mpv", "log mentions the user's mpv folder")
        else:
            rep.add(OK, "mpv ignores %APPDATA%\\mpv", "portable mode active")
        if "wt-player ready" in text:
            rep.add(OK, "player script loaded", "scripts/wt-player (initialised)")
        else:
            rep.add(FAIL, "player script loaded", "wt-player did not report ready in the mpv log")
        if "watchtracker" in text:
            rep.add(OK, "tracker script loaded", "scripts/watchtracker.lua")
        else:
            rep.add(FAIL, "tracker script loaded", "no sign of watchtracker.lua in the mpv log")
        files = list(spool.glob("*.jsonl"))
        if len(files) != 1:
            rep.add(FAIL, "playback events captured", f"expected 1 spool file, found {len(files)}")
            return
        events = [json.loads(l) for l in files[0].read_text(encoding="utf-8").splitlines() if l.strip()]
        kinds = [e["t"] for e in events]
        need = {"instance", "start", "load", "play", "cp", "end", "bye"}
        missing = need - set(kinds)
        if missing:
            rep.add(FAIL, "playback events captured", f"missing {sorted(missing)}; got {kinds}")
        else:
            rep.add(OK, "playback events captured", f"{len(events)} events ({kinds.count('cp')} checkpoints)",
                    instance=events[0]["iid"])
        # Only samples taken after the script anchored its wall clock (wa) are
        # comparable; the first second of a run is not.
        cps = [e for e in events if e["t"] == "cp" and e.get("wa") and not e.get("p")]
        gaps = [(b["w"] - a["w"]) / 1000 for a, b in zip(cps, cps[1:])]
        if gaps:
            mx = max(gaps)
            rep.add(OK if mx <= 1.25 else WARN, "checkpoint interval",
                    f"max {mx:.2f}s, mean {sum(gaps) / len(gaps):.2f}s over {len(gaps)} intervals (target 1.0s)",
                    max_gap_s=mx)
        end = next((e for e in events if e["t"] == "end"), {})
        rep.add(OK if end.get("reason") == "eof" else WARN, "end-of-file detection",
                f"end reason: {end.get('reason')}")
    except subprocess.TimeoutExpired:
        rep.add(FAIL, "headless mpv run", "timed out")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def check_db(paths: Paths, rep: Report) -> None:
    if not paths.db.exists():
        rep.add(WARN, "database", f"{paths.db} not created yet (run `watch init`)")
        return
    try:
        conn = sqlite3.connect(str(paths.db), timeout=10)
        conn.row_factory = sqlite3.Row
        r = integrity_report(conn)
        rep.add(OK if r["ok"] else FAIL, "database integrity",
                f"integrity_check={r['integrity_check'][:3]}, fk violations={len(r['foreign_key_violations'])}, "
                f"schema v{r['schema_version']}/{r['latest_version']}, journal={r['journal_mode']}")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        rep.add(OK, "database writable", str(paths.db))
        errs = conn.execute("SELECT COUNT(*) FROM ingest_error").fetchone()[0]
        rep.add(OK if errs == 0 else WARN, "ingest errors", f"{errs} malformed/partial line(s) recorded")
        lat = conn.execute(
            "SELECT SUM(cp_latency_sum_ms), SUM(cp_latency_n), MAX(cp_latency_max_ms), MAX(cp_gap_max_ms),"
            " COUNT(*) FROM (SELECT * FROM playback_session WHERE cp_latency_n > 0"
            " ORDER BY started_at DESC LIMIT 20)").fetchone()
        if lat[1]:
            rep.add(INFO, "checkpoint commit latency (last 20 sessions)",
                    f"mean {lat[0] / lat[1]:.0f} ms, max {lat[2]:.0f} ms sample->durable commit; "
                    f"max interval between checkpoints {lat[3] or 0} ms")
        m = kv_get(conn, "daemon.metrics")
        if m:
            d = json.loads(m)
            rep.add(INFO, "ingester metrics", f"latency p50/p95/max {d['latency_ms']}, commit {d['commit_ms']}, "
                    f"process {d['process']}")
        unresolved = conn.execute("SELECT COUNT(*) FROM pending_reconciliation WHERE resolved_at IS NULL").fetchone()[0]
        if unresolved:
            rep.add(WARN, "identity reconciliation", f"{unresolved} item(s) need review: `watch pending`")
        active = conn.execute(
            "SELECT id, pid, started_at FROM player_instance WHERE status='active'").fetchall()
        ids = [a["id"] for a in active]
        rep.add(OK if len(ids) == len(set(ids)) else FAIL, "player session identities",
                f"{len(ids)} active player instance(s), all distinct")
        conn.close()
    except sqlite3.Error as e:
        rep.add(FAIL, "database", str(e))


def check_spool(paths: Paths, rep: Report) -> None:
    pending = 0
    files = list(paths.spool.glob("*.jsonl")) if paths.spool.exists() else []
    if paths.db.exists() and files:
        conn = sqlite3.connect(str(paths.db), timeout=10)
        offs = dict(conn.execute("SELECT name, offset FROM spool_file").fetchall())
        conn.close()
        for f in files:
            pending += max(0, f.stat().st_size - offs.get(f.name, 0))
    st = daemon.status(paths)
    if st["running"]:
        rep.add(OK, "background ingester", f"running (pid {st['pid']}), heartbeat {st['heartbeat_age_s']:.0f}s ago"
                if st["heartbeat_age_s"] is not None else f"running (pid {st['pid']})")
    else:
        rep.add(INFO, "background ingester", "not running (players start it on demand; events queue in data\\spool)")
    rep.add(OK if pending < 65536 or st["running"] else WARN, "event queue",
            f"{len(files)} spool file(s), {pending} byte(s) not yet ingested")


def check_apps(paths: Paths, rep: Report) -> None:
    # anime-sh
    if (paths.anime_sh_env / "anime_sh").exists():
        env = anime_adapter.child_env(paths)
        code, out, err = _run([str(paths.python_exe), "-s", "-c",
                               "import sys; sys.path.insert(0, sys.argv[1]);"
                               "from anime_sh.infra.players.mpv import resolve_binary;"
                               "from anime_sh.config import paths as p;"
                               "print(resolve_binary('mpv')); print(p.data_dir()); print(p.config_dir()); print(p.cache_dir())",
                               str(paths.anime_sh_env)], env=env, timeout=60)
        lines = out.strip().splitlines()
        if code == 0 and len(lines) == 4:
            mpv_path, *dirs = lines
            same = Path(mpv_path).resolve() == paths.mpv_exe.resolve() if mpv_path != "None" else False
            rep.add(OK if same else FAIL, "anime-sh player path", mpv_path)
            inside = all(paths.is_inside_root(d) for d in dirs)
            rep.add(OK if inside else FAIL, "anime-sh state location", "; ".join(dirs))
        else:
            rep.add(FAIL, "anime-sh", f"could not import (exit {code}): {err.strip()[-300:]}")
        mpv_src = (paths.anime_sh_env / "anime_sh" / "infra" / "players" / "mpv.py")
        if mpv_src.exists() and "watchtracker-identity" in mpv_src.read_text(encoding="utf-8"):
            rep.add(OK, "anime-sh identity handoff", "episode identity is passed to mpv")
        else:
            rep.add(FAIL, "anime-sh identity handoff", "installed anime-sh lacks the integration patch")
    else:
        rep.add(WARN, "anime-sh", "not installed in envs\\anime-sh")
    # MovieBox
    exe = paths.moviebox_exe
    if exe.exists():
        blob = exe.read_bytes()
        patched = b"MOVIEBOX_LOG_DIR" in blob
        rep.add(OK if patched else FAIL, "MovieBox-TUI build",
                f"{exe.name} ({exe.stat().st_size // 1024} KiB){'' if patched else ' - missing log-dir patch'}")
        env = moviebox_adapter.child_env(paths)
        rep.add(OK if Path(env["MOVIEBOX_MPV_PATH"]).resolve() == paths.mpv_exe.resolve() else FAIL,
                "MovieBox-TUI player path", env["MOVIEBOX_MPV_PATH"])
        dirs = [env[k] for k in ("MOVIEBOX_CONFIG_DIR", "MOVIEBOX_DATA_DIR", "MOVIEBOX_CACHE_DIR", "MOVIEBOX_LOG_DIR")]
        rep.add(OK if all(paths.is_inside_root(d) for d in dirs) else FAIL, "MovieBox-TUI state location",
                "; ".join(dirs))
        cfgp = moviebox_adapter.config_dir(paths) / "config.json"
        if cfgp.exists():
            data = json.loads(cfgp.read_text(encoding="utf-8"))
            rep.add(OK if data.get("auto_update") is False else WARN, "MovieBox-TUI self-update",
                    "disabled" if data.get("auto_update") is False else "enabled (would replace the patched build)")
    else:
        rep.add(WARN, "MovieBox-TUI", "not built (build\\moviebox\\moviebox-tui.exe)")


def check_identity(rep: Report) -> None:
    """Self-test of identity resolution against an in-memory database."""
    from .db import migrate
    from . import identity as im
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    a = im.resolve_anime_sh(conn, {"src": "anime-sh", "anilist": 21, "episode": 5, "title": "One Piece"})
    b = im.resolve_moviebox(conn, {"src": "moviebox", "provider": "moviebox", "subject_id": "123",
                                   "season": 1, "episode": 2, "title": "Show"})
    c = im.resolve_moviebox(conn, {"src": "moviebox", "provider": "moviebox", "subject_id": "123",
                                   "season": 1, "episode": 3, "title": "Show"})
    ok = len({a, b, c}) == 3 and im.display_label(conn, b).endswith("S01E02")
    rep.add(OK if ok else FAIL, "identity resolution self-test",
            f"{im.display_label(conn, a)} | {im.display_label(conn, b)} | {im.display_label(conn, c)}")


def check_containment(paths: Paths, rep: Report) -> None:
    locations = {
        "database": paths.db, "spool": paths.spool, "logs": paths.logs, "app state": paths.apps_state,
        "mpv config": paths.mpv_portable_config, "temp": paths.tmp, "cache": paths.cache,
    }
    outside = [k for k, v in locations.items() if not paths.is_inside_root(v)]
    rep.add(OK if not outside else FAIL, "runtime state inside project folder",
            "all inside " + str(paths.root) if not outside else "outside: " + ", ".join(outside))
    la, ra = os.environ.get("LOCALAPPDATA", ""), os.environ.get("APPDATA", "")
    leaks = []
    for p in (Path(la) / "anime-sh", Path(la) / "moviebox-tui", Path(ra) / "moviebox-tui", Path(la) / "mpv",
              Path(ra) / "anime-sh"):
        if p.exists():
            leaks.append(str(p))
    if leaks:
        rep.add(WARN, "external app folders", "exist (check whether they predate this project): " + "; ".join(leaks))
    else:
        rep.add(OK, "external app folders", "none of anime-sh / moviebox-tui / mpv state exists under the profile")


def run(paths: Paths, *, deep: bool = True) -> Report:
    rep = Report()
    try:
        cfg = load_config(paths.config_file)
        rep.add(OK, "configuration", str(paths.config_file))
    except Exception as e:  # noqa: BLE001 - report, do not crash
        cfg = Config()
        rep.add(FAIL, "configuration", str(e))
    py = paths.python_exe
    rep.add(OK if py.exists() else FAIL, "bundled Python", str(py))
    check_mpv(paths, rep, deep=deep)
    check_db(paths, rep)
    check_spool(paths, rep)
    check_apps(paths, rep)
    check_identity(rep)
    check_containment(paths, rep)
    _ = cfg
    return rep
