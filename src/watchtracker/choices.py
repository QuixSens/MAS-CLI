"""Which release (quality / source) of a film or episode the viewer plays.

Continue Watching, History and a title's page all ask here, so they agree. A choice belongs to the tracker's
identity key of the film / episode on one source ("moviebox:<provider>:<subject>[:s<S>e<E>]"): it survives
restarts, refreshed metadata and re-listed releases. Titles that are the same work on other sources share
their choices through the caller, which passes every copy's key (watchtracker.works decides what is a copy).

The rules:
  * what the viewer picked is remembered as 'chosen', and only another pick replaces it - a release played
    because theirs would not open ('fallback') or one picked for them ('auto') never does;
  * a row is written once playback has really started, so a pick that would not open changes nothing;
  * the next episode of a show follows the last choice made anywhere in the show.
"""

from __future__ import annotations

import re

from .db import now_ms, transaction

FIELDS = ("identity_key", "title_key", "provider", "subject", "season", "episode", "filename", "quality",
          "resolution", "tier", "codec", "language", "size_bytes", "basis", "played_at")
BASES = ("chosen", "auto", "fallback")
_EPISODE = re.compile(r":s\d+e\d+$")


def title_key(identity_key: str) -> str:
    """"moviebox:p:s:s1e2" -> "moviebox:p:s"; a film's key is its own."""
    return _EPISODE.sub("", identity_key)


def record(conn, *, identity_key: str, provider: str, subject: str, season: int, episode: int, release: dict,
           basis: str) -> bool:
    """Remember a release that has started playing. False when an earlier choice of the viewer's stands."""
    if basis not in BASES:
        raise ValueError(f"basis must be one of {BASES}")
    if not release.get("filename"):
        return False
    with transaction(conn):
        row = conn.execute("SELECT basis FROM release_choice WHERE identity_key=?", (identity_key,)).fetchone()
        if row is not None and row["basis"] == "chosen" and basis != "chosen":
            # The same file again is not a different decision: it only counts as played now.
            conn.execute("UPDATE release_choice SET played_at=? WHERE identity_key=? AND filename=?",
                         (now_ms(), identity_key, release["filename"]))
            return False
        conn.execute(
            f"INSERT OR REPLACE INTO release_choice({', '.join(FIELDS)}) VALUES ({', '.join('?' * len(FIELDS))})",
            (identity_key, title_key(identity_key), provider, subject, season, episode, release["filename"],
             release.get("quality"), release.get("resolution") or None, release.get("tier"), release.get("codec"),
             release.get("language"), release.get("size_bytes") or None, basis, now_ms()))
    return True


def forget(conn, identity_key: str) -> int:
    """Drop what is remembered for a title removed from the history (a show's key: all its episodes)."""
    return conn.execute("DELETE FROM release_choice WHERE identity_key=? OR title_key=?",
                        (identity_key, identity_key)).rowcount


def lookup(conn, identity_keys: list[str]) -> list[dict]:
    """What to play for a film / episode, best first: its own choices on any copy (the viewer's before
    automatic ones, newest first; `exact`), then - for an episode - those of the show's other episodes."""
    if not identity_keys:
        return []

    def rows(column, keys):
        q = ",".join("?" * len(keys))
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM release_choice WHERE {column} IN ({q})"
            " ORDER BY basis='chosen' DESC, played_at DESC LIMIT 20", keys).fetchall()]
    own = rows("identity_key", identity_keys)
    for r in own:
        r["exact"] = True
    titles = sorted({title_key(k) for k in identity_keys if title_key(k) != k})
    others = [r for r in rows("title_key", titles) if r["identity_key"] not in identity_keys] if titles else []
    for r in others:
        r["exact"] = False
    return own + others
