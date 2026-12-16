"""Decisions shared by the CLI and the website: how a title is resumed.

`resume_plan` answers *where* and *from which position* a title would be
resumed, without printing or starting anything. The CLI (`watch resume`)
and the website both act on the same plan, so they cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .identity import display_label
from .model import resume_target


@dataclass(frozen=True)
class ResumePlan:
    media_id: int
    label: str
    position: float
    # mpv        play `target` in the bundled mpv
    # anime-sh   open the show in anime-sh (`app_args`)
    # moviebox   resume from MovieBox-TUI's Continue Watching (short-lived stream links)
    # drive      a Google Drive file: the website plays it through its local server (`target` = file id)
    # youtube    a YouTube video: the website plays it through yt-dlp (`target` = video id)
    # unavailable  no playable source is known
    route: str
    target: str | None = None
    target_kind: str | None = None       # file | url | other
    app_args: tuple[str, ...] = ()


def resume_plan(conn, cfg: Config, media_id: int, *, from_start: bool = False) -> ResumePlan | None:
    """None when there is no such media."""
    m = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if m is None:
        return None
    p = conn.execute("SELECT * FROM media_progress WHERE media_id=?", (m["id"],)).fetchone()
    pos = 0.0 if from_start else resume_target(p["resume_position"] if p else None,
                                               bool(p and p["latest_completed"]), cfg.tracking.resume_completed)
    label = display_label(conn, m["id"])
    key = m["identity_key"]
    if key.startswith("anilist:"):
        aid = key.split(":")[1]
        ep = m["episode_number"] if m["kind"] == "episode" else 1
        return ResumePlan(m["id"], label, pos, "anime-sh", app_args=("play", f"anilist:{aid}", "-e", f"{ep:g}"))
    if key.startswith("moviebox:"):
        return ResumePlan(m["id"], label, pos, "moviebox")
    if key.startswith("drive:"):
        # A file in the user's Google Drive: the website plays it again through its local server.
        s = conn.execute("SELECT locator FROM media_source WHERE media_id=? AND kind='other' AND locator LIKE 'drive:%'"
                         " ORDER BY last_seen DESC LIMIT 1", (m["id"],)).fetchone()
        if s is not None:
            return ResumePlan(m["id"], label, pos, "drive", target=s["locator"].split(":", 1)[1], target_kind="other")
    if key.startswith("youtube:") and not key.startswith("youtube:list:"):
        return ResumePlan(m["id"], label, pos, "youtube", target=key.split(":", 1)[1], target_kind="url")
    for s in conn.execute(
            "SELECT * FROM media_source WHERE media_id=? AND replayable=1 ORDER BY last_seen DESC", (m["id"],)):
        if s["kind"] == "file" and Path(s["locator"]).exists():
            return ResumePlan(m["id"], label, pos, "mpv", target=s["locator"], target_kind="file")
        if s["kind"] in ("url", "other"):
            return ResumePlan(m["id"], label, pos, "mpv", target=s["locator"], target_kind=s["kind"])
    return ResumePlan(m["id"], label, pos, "unavailable")
