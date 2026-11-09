"""Every location the project uses, derived from the project root.

The root is the folder that contains ``src\\watchtracker``. Nothing here reads
the user profile: moving the folder moves everything with it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_DEFAULT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Paths:
    root: Path
    data: Path

    @classmethod
    def default(cls) -> "Paths":
        root = _DEFAULT_ROOT
        # Android (Chaquopy): the project root is the app's files\wt folder, not the source tree.
        override = os.environ.get("WATCHTRACKER_ROOT")
        if override:
            root = Path(override)
        # Tests (and only tests) point the state at a scratch folder inside ROOT.
        data = os.environ.get("WATCHTRACKER_DATA_DIR")
        return cls(root=root, data=Path(data) if data else root / "data")

    # -- state ------------------------------------------------------------
    @property
    def db(self) -> Path:
        return self.data / "watch.db"

    @property
    def spool(self) -> Path:
        return self.data / "spool"

    @property
    def spool_archive(self) -> Path:
        return self.data / "spool" / "archive"

    @property
    def run(self) -> Path:
        return self.data / "run"

    @property
    def backups(self) -> Path:
        return self.data / "backups"

    @property
    def exports(self) -> Path:
        return self.data / "exports"

    @property
    def heartbeat(self) -> Path:
        return self.run / "daemon.heartbeat"

    @property
    def daemon_lock(self) -> Path:
        return self.run / "daemon.lock"

    @property
    def daemon_pid(self) -> Path:
        return self.run / "daemon.pid"

    @property
    def stop_flag(self) -> Path:
        return self.run / "daemon.stop"

    @property
    def ingest_lock(self) -> Path:
        return self.run / "ingest.lock"

    @property
    def apps_state(self) -> Path:
        return self.data / "apps"

    # -- project files ----------------------------------------------------
    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def config_file(self) -> Path:
        return self.root / "config" / "watchtracker.toml"

    @property
    def logs(self) -> Path:
        # An alternate data directory (tests) keeps its logs with it.
        if self.data != self.root / "data":
            return self.data / "logs"
        return self.root / "logs"

    @property
    def tmp(self) -> Path:
        return self.root / "tmp"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def downloads(self) -> Path:
        return self.root / "downloads"

    @property
    def mpv_dir(self) -> Path:
        return self.root / "vendor" / "mpv"

    @property
    def mpv_exe(self) -> Path:
        return self.mpv_dir / "mpv.exe"

    @property
    def mpv_portable_config(self) -> Path:
        return self.mpv_dir / "portable_config"

    @property
    def mpv_config_source(self) -> Path:
        return self.root / "src" / "mpv" / "portable_config"

    @property
    def python_exe(self) -> Path:
        return self.root / "vendor" / "python" / "python.exe"

    @property
    def pythonw_exe(self) -> Path:
        return self.root / "vendor" / "python" / "pythonw.exe"

    @property
    def entry_script(self) -> Path:
        return self.root / "src" / "watchtracker_main.py"

    @property
    def ffmpeg_dir(self) -> Path:
        return self.root / "vendor" / "ffmpeg"

    @property
    def anime_sh_src(self) -> Path:
        return self.root / "apps" / "anime-sh"

    @property
    def anime_sh_env(self) -> Path:
        return self.root / "envs" / "anime-sh"

    @property
    def moviebox_src(self) -> Path:
        return self.root / "apps" / "MovieBox-Tui"

    @property
    def moviebox_exe(self) -> Path:
        return self.root / "build" / "moviebox" / "moviebox-tui.exe"

    def ensure(self) -> None:
        for p in (self.data, self.spool, self.spool_archive, self.run, self.backups,
                  self.exports, self.apps_state, self.logs, self.tmp, self.cache,
                  self.downloads):
            p.mkdir(parents=True, exist_ok=True)

    def is_inside_root(self, path: os.PathLike | str) -> bool:
        try:
            Path(path).resolve().relative_to(self.root.resolve())
            return True
        except ValueError:
            return False
