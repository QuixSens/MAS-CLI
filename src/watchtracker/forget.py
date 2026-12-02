"""Removing a title from the watch history, everywhere it is recorded.

Order: a verified backup of the canonical database first (so `watch restore`
undoes it), then the canonical records, then the owning app's own history
(anime-sh's database, MovieBox's history.json - the latter only while MovieBox
is closed).
"""

from __future__ import annotations

from . import backup as backup_mod
from . import choices
from . import library as lib
from .adapters import anime_sh as anime_adapter
from .adapters import moviebox as moviebox_adapter
from .config import Config
from .paths import Paths


def has_records(conn, media_id: int) -> bool:
    _, ids = lib._family(conn, media_id, whole_show=True)
    q = ",".join("?" * len(ids))
    return bool(conn.execute(
        f"SELECT 1 FROM playback_session WHERE media_id IN ({q}) UNION ALL "
        f"SELECT 1 FROM imported_progress WHERE media_id IN ({q}) LIMIT 1", (*ids, *ids)).fetchone())


def forget(paths: Paths, conn, cfg: Config, media_id: int, *, whole_show: bool = True,
           apps: bool = True, backup: bool = True) -> dict:
    result: dict = {}
    if backup:
        result["backup"] = backup_mod.backup(paths, conn, label="pre-remove")["path"]
    removed = lib.remove_from_history(conn, cfg, media_id, whole_show=whole_show)
    result.update(removed)
    choices.forget(conn, removed["identity_key"])
    if apps:
        result.update(_forget_in_app(paths, removed["identity_key"]))
    return result


def forget_many(paths: Paths, conn, cfg: Config, media_ids: list[int], *, whole_show: bool = False,
                apps: bool = True, backup: bool = True) -> dict:
    """forget() for several records of one title - its copies from different sources - with one
    backup and one transaction for the canonical records; then each owning app's own history."""
    result: dict = {}
    if backup:
        result["backup"] = backup_mod.backup(paths, conn, label="pre-remove")["path"]
    removed = lib.remove_titles(conn, cfg, media_ids, whole_show=whole_show)
    result.update(removed)
    for r in removed["removed"]:
        choices.forget(conn, r["identity_key"])
    if apps:
        result["apps"] = []
        for r in removed["removed"]:
            try:
                result["apps"].append({"identity_key": r["identity_key"], **_forget_in_app(paths, r["identity_key"])})
            except Exception as e:  # noqa: BLE001 - the canonical removal stands; removal marks keep it out
                result["apps"].append({"identity_key": r["identity_key"], "error": f"{type(e).__name__}: {e}"})
    return result


def _forget_in_app(paths: Paths, key: str) -> dict:
    """Clear a title (or one episode) from the history of the app that owns its identity key."""
    if key.startswith("anilist:"):
        parts = key.split(":")
        episode = float(parts[2][1:]) if len(parts) > 2 and parts[2].startswith("e") else None
        return {"anime-sh": anime_adapter.forget(paths, int(parts[1]), episode)}
    if key.startswith("moviebox:"):
        found = moviebox_adapter._key_parts(key)
        if found:
            provider, subject, season, episode = found
            if key.count(":") > 2:     # an episode key
                return {"moviebox": moviebox_adapter.forget(paths, provider, subject, season, episode)}
            return {"moviebox": moviebox_adapter.forget(paths, provider, subject)}
    return {}


def apply_anime_sh_removals(paths: Paths, conn, cfg: Config) -> list[dict]:
    """Forget shows that were removed inside anime-sh since the last sync."""
    out = []
    backed_up = False
    for aid in anime_adapter.detect_removals(conn, paths):
        row = conn.execute("SELECT id FROM media WHERE identity_key=? AND merged_into IS NULL",
                           (f"anilist:{aid}",)).fetchone()
        if row is None or not has_records(conn, row[0]):
            continue
        out.append(forget(paths, conn, cfg, row[0], apps=False, backup=not backed_up))
        backed_up = True
    return out
