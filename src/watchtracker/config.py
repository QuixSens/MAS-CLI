"""Tracker settings: built-in defaults overlaid with config\\watchtracker.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

DEFAULT_TOML = """\
# Portable watch tracker settings. Delete a line to get the built-in default.

[tracking]
# Fraction of the duration that natural playback must reach for a title to
# count as watched when you stop before the end.
completion_threshold = 0.90
# Fraction of the duration that must actually have been played (seeks excluded,
# summed over the sessions since the last completion) before either the
# threshold or a natural end-of-file can mark a title watched.
min_completion_coverage = 0.50
# What resuming a title you completed does: "restart" from 0:00, or "keep"
# the last position.
resume_completed = "restart"
# A session shorter than this (active seconds, no seeks) does not move the
# resume position - an accidental open does not lose your place.
min_resume_session_seconds = 3.0
# Titles stopped before this many seconds are not listed as resumable.
resumable_min_seconds = 30.0

[ingest]
# How often the background ingester looks for new player events (seconds).
poll_interval = 0.25
# Archived spool files older than this are deleted (days, 0 keeps them).
spool_retention_days = 90

[apps]
# Write newer canonical progress back into the apps before launching them.
sync_anime_sh = true
sync_moviebox = true

[backup]
# Daily copies of the database the background tracker keeps in data\\backups
# (0 turns them off). They are made when the tracker is running, and at most once a day.
daily_keep = 14
"""


@dataclass
class TrackingConfig:
    completion_threshold: float = 0.90
    min_completion_coverage: float = 0.50
    resume_completed: str = "restart"
    min_resume_session_seconds: float = 3.0
    resumable_min_seconds: float = 30.0


@dataclass
class IngestConfig:
    poll_interval: float = 0.25
    spool_retention_days: int = 90


@dataclass
class AppsConfig:
    sync_anime_sh: bool = True
    sync_moviebox: bool = True


@dataclass
class BackupConfig:
    daily_keep: int = 14


@dataclass
class Config:
    tracking: TrackingConfig = field(default_factory=TrackingConfig)
    ingest: IngestConfig = field(default_factory=IngestConfig)
    apps: AppsConfig = field(default_factory=AppsConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)


class ConfigError(Exception):
    pass


def _apply(section_obj, values: dict, section: str) -> None:
    known = {f.name: f for f in fields(section_obj)}
    for key, value in values.items():
        if key not in known:
            raise ConfigError(f"unknown setting [{section}] {key}")
        current = getattr(section_obj, key)
        if isinstance(current, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"[{section}] {key} must be true or false")
        elif isinstance(current, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigError(f"[{section}] {key} must be a number")
            value = type(current)(value)
        setattr(section_obj, key, value)


def load_config(path: Path | None) -> Config:
    cfg = Config()
    if path is None or not path.exists():
        return cfg
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    for section, values in raw.items():
        target = getattr(cfg, section, None)
        if target is None or not isinstance(values, dict):
            raise ConfigError(f"unknown section [{section}] in {path}")
        _apply(target, values, section)
    t = cfg.tracking
    if not 0.5 <= t.completion_threshold <= 1.0:
        raise ConfigError("tracking.completion_threshold must be between 0.5 and 1.0")
    if not 0.0 <= t.min_completion_coverage <= 1.0:
        raise ConfigError("tracking.min_completion_coverage must be between 0 and 1")
    if t.resume_completed not in ("restart", "keep"):
        raise ConfigError('tracking.resume_completed must be "restart" or "keep"')
    if cfg.backup.daily_keep < 0:
        raise ConfigError("backup.daily_keep cannot be negative")
    return cfg


def write_default(path: Path) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_TOML, encoding="utf-8")
    return True
