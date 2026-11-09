"""One canonical record per film or show ("work") across every source.

The tracker keys what it plays by source: `local:<title>:y<year>` for a file,
`moviebox:<provider>:<subject>` for MovieBox-TUI (MovieBox, 4KHDHub, ...),
`anilist:<id>` for anime-sh. The same film watched from a file, from MovieBox
and from 4KHDHub is therefore three media rows, each with its own sessions and
resume point - which stays, because that is what plays each copy again. Since
schema v3 every show-level row (a film, or a series with its episodes) points
at one `work` (media.work_id): the film itself. Lists, status and the film page
are per work; nothing recorded is moved or rewritten to link rows, so a wrong
link is undone by pointing one row at a new work (`split`).

Rows are linked, strongest evidence first:
  1. the same IMDb id on two works (set when the website identifies a work on
     Wikidata / TMDb) merges them - `set_external_ids`;
  2. otherwise the title rules below, against every member of a candidate work;
  3. otherwise the row is a work of its own.
AniList / MAL titles are their own works (anime-sh is their only source).

Two show-level records are the same work by title when all hold:
  * both are the same kind (a film never joins a series);
  * their titles normalise to the same text (case, accents, punctuation, a
    leading "The", a trailing "(2026)", MovieBox's season span "S1-S5" and
    language tags such as "[Hindi]" or "(Hindi Dubbed)" ignored);
  * their years agree: equal; for films one year apart only with compatible
    known durations; for series a 4KHDHub year later than the other one
    (4KHDHub reports the last air year of a show); a missing year joins only
    with compatible known durations;
  * nothing contradicts it: known film durations, or the same episode of two
    series, must be compatible (as for local files: within 5 % or 90 s), and
    no other member of the work disagrees on year or duration.
So remakes (same title, another year) and look-alike titles stay apart. When a
row fits two different works it joins neither and is flagged for a person.

Matching is idempotent: a row keeps its work. The one automatic move is an
unconfirmed work of a single row (no external id, not decided by a person)
joining a work that fits it - e.g. a MovieBox title first seen before its name
was known. Works that hold several rows are never split automatically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .db import kv_set, now_ms
from .identity import durations_compatible
from .parse import normalize_title

_LANG = {
    "hindi", "tamil", "telugu", "malayalam", "kannada", "bengali", "bangla", "marathi", "punjabi", "urdu",
    "gujarati", "english", "spanish", "latino", "castellano", "french", "german", "italian", "portuguese",
    "brazilian", "russian", "arabic", "turkish", "persian", "indonesian", "malay", "thai", "vietnamese",
    "filipino", "tagalog", "korean", "japanese", "chinese", "mandarin", "cantonese", "polish", "dutch",
    "dub", "dubbed", "sub", "subbed", "subs", "audio", "dual", "multi", "original", "version", "ver", "and",
}
_TAG = re.compile(r"\s*[\[(]([^\[\]()]{1,60})[\])]")
_YEAR_SUFFIX = re.compile(r"\s*\((?:19|20)\d{2}\)\s*$")
# MovieBox search lists a show as "Stranger Things S1-S5" (its details say "Stranger Things"). Only this
# compact form: "Season 2" titles (AniList) name a work of their own.
_SEASON_SPAN = re.compile(r"\s+S\d{1,2}(?:\s*-\s*S\d{1,2})?\s*$", re.IGNORECASE)

# Show-level rows that have a work. A local file named without a year is parsed as a plain "video";
# when it is feature-length it may be a film, so it takes part too (as a film, needing a fitting length).
FILM_MIN_S = 2400
ELIGIBLE = ("parent_id IS NULL AND merged_into IS NULL AND (kind IN ('movie', 'series')"
            f" OR (kind = 'video' AND identity_key LIKE 'local:%' AND duration >= {FILM_MIN_S}))")
# Anime keys are excluded from title matching.
_OWN_WORK_PREFIXES = ("anilist:", "mal:")
MOVED_KEY = "work.moved.{}"          # kv: a work merged into another -> the one it became


def work_title(title: str | None) -> str:
    """The comparable form of a title (see the module docstring)."""
    t = _YEAR_SUFFIX.sub("", title or "")
    t = normalize_title(_SEASON_SPAN.sub("", _TAG.sub(lambda m: "" if _language_tag(m) else m.group(0), t)))
    return t[4:] if t.startswith("the ") and len(t) > 4 else t


def search_title(title: str | None) -> str:
    """The title as a search query: readable, but without what the sources' own titles lack - a trailing
    "(2026)", a language tag or MovieBox's season span ("The Night Manager [Hindi] S1-S2" -> "The Night
    Manager"). The hub sites match their title index word for word, so "[Hindi]" alone finds nothing there."""
    t = _YEAR_SUFFIX.sub("", title or "")
    t = _TAG.sub(lambda m: "" if _language_tag(m) else m.group(0), t)
    return " ".join(_SEASON_SPAN.sub("", t).split())


def _language_tag(m: re.Match) -> bool:
    words = normalize_title(m.group(1)).split()
    return bool(words) and all(w in _LANG for w in words)


def dubbed(title: str | None) -> bool:
    """Whether a title names its audio ("[Hindi]", "(Hindi Dubbed)"): a dub's own listing."""
    return any(_language_tag(m) for m in _TAG.finditer(title or ""))


def provider_of(identity_key: str | None) -> str | None:
    """moviebox / fourkhdhub / ... for MovieBox-TUI keys, "local" for local files, else None."""
    key = identity_key or ""
    if key.startswith("local:"):
        return "local"
    parts = key.split(":", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "moviebox" else None


def matchable(identity_key: str | None) -> bool:
    return not (identity_key or "").startswith(_OWN_WORK_PREFIXES)


@dataclass
class Title:
    """What a show-level record (or a catalog title never played) says about itself."""
    kind: str                                    # movie | series
    title: str
    year: int | None = None
    provider: str | None = None
    duration: float | None = None                # films
    episodes: dict = field(default_factory=dict)  # series: (season, episode) -> duration
    id: int | None = None
    key: str | None = None                       # identity key of the record

    @property
    def norm(self) -> str:
        return work_title(self.title)


def _years_agree(a: Title, b: Title, evidence: bool) -> bool:
    if a.year and b.year:
        if a.year == b.year:
            return True
        if a.kind == "series":
            later, earlier = (a, b) if a.year > b.year else (b, a)
            return later.provider == "fourkhdhub" and earlier.provider != "fourkhdhub"
        return abs(a.year - b.year) == 1 and evidence
    return evidence                               # a missing year needs positive evidence


def _shared_episodes(a: Title, b: Title) -> list:
    return [k for k in a.episodes if k in b.episodes and a.episodes[k] and b.episodes[k]]


def same_work(a: Title, b: Title) -> bool:
    if a.kind != b.kind or a.kind not in ("movie", "series") or not a.norm or a.norm != b.norm:
        return False
    if a.kind == "movie":
        known = bool(a.duration and b.duration)
        if known and not durations_compatible(a.duration, b.duration):
            return False
        return _years_agree(a, b, evidence=known)
    shared = _shared_episodes(a, b)
    if any(not durations_compatible(a.episodes[k], b.episodes[k]) for k in shared):
        return False
    return _years_agree(a, b, evidence=bool(shared))


def conflicts(a: Title, b: Title) -> bool:
    """Known facts say these are different titles (not merely: too little is known to say they match)."""
    if a.kind != b.kind:
        return True
    if a.kind == "movie":
        known = bool(a.duration and b.duration)
        if known and not durations_compatible(a.duration, b.duration):
            return True
        return bool(a.year and b.year) and not _years_agree(a, b, evidence=known)
    shared = _shared_episodes(a, b)
    if any(not durations_compatible(a.episodes[k], b.episodes[k]) for k in shared):
        return True
    return bool(a.year and b.year) and not _years_agree(a, b, evidence=bool(shared))


def fits(t: Title, members: list[Title]) -> bool:
    """t belongs with this group: it matches one member and contradicts none."""
    return any(same_work(t, m) for m in members) and not any(conflicts(t, m) for m in members)


# ---------------------------------------------------------------------------
# reading rows

def _titles(conn, where: str = "", params=()) -> dict[int, Title]:
    rows = conn.execute(
        f"SELECT id, kind, title, year, identity_key, duration FROM media WHERE {ELIGIBLE} {where}", params).fetchall()
    titles = {r["id"]: Title(work_kind(r["kind"]), r["title"], r["year"], provider_of(r["identity_key"]), r["duration"],
                             id=r["id"], key=r["identity_key"]) for r in rows if matchable(r["identity_key"])}
    series = [i for i, t in titles.items() if t.kind == "series"]
    for chunk in range(0, len(series), 500):
        ids = series[chunk:chunk + 500]
        q = ",".join("?" * len(ids))
        for r in conn.execute(
                "SELECT parent_id, season_number, episode_number, duration FROM media"
                f" WHERE parent_id IN ({q}) AND kind = 'episode' AND merged_into IS NULL", ids).fetchall():
            if r["duration"]:
                titles[r["parent_id"]].episodes[(r["season_number"] or 0, int(r["episode_number"] or 0))] = r["duration"]
    return titles


def _title_of(conn, media_id: int) -> Title | None:
    return _titles(conn, "AND id = ?", (media_id,)).get(media_id)


def _work_members(conn, work_id: int) -> dict[int, Title]:
    return _titles(conn, "AND work_id = ?", (work_id,))


# ---------------------------------------------------------------------------
# linking (inside the caller's transaction)

def work_kind(media_kind: str) -> str:
    return "series" if media_kind == "series" else "movie"


def _new_work(conn, row, basis: str = "single", locked: bool = False) -> int:
    now = now_ms()
    cur = conn.execute(
        "INSERT INTO work(kind, title, title_key, year, basis, locked, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (work_kind(row["kind"]), row["title"], work_title(row["title"]) or normalize_title(row["title"]), row["year"],
         basis, int(locked), now, now))
    return cur.lastrowid


def _set_work(conn, media_id: int, work_id: int) -> None:
    conn.execute("UPDATE media SET work_id=?, updated_at=? WHERE id=?", (work_id, now_ms(), media_id))


def _drop_if_empty(conn, work_id: int) -> None:
    if conn.execute("SELECT 1 FROM media WHERE work_id=? LIMIT 1", (work_id,)).fetchone() is None:
        conn.execute("DELETE FROM work WHERE id=?", (work_id,))


def _candidates(conn, t: Title, exclude: int | None) -> list[int]:
    """Works this title fits (title rules; works whose external id is known still take title matches)."""
    out = []
    for w in conn.execute("SELECT id FROM work WHERE kind=? AND title_key=? AND id IS NOT ?",
                          (t.kind, t.norm, exclude)).fetchall():
        members = list(_work_members(conn, w["id"]).values())
        if members and fits(t, members):
            out.append(w["id"])
    return out


def _flag_ambiguous(conn, media_id: int, works: list[int]) -> None:
    detail = f"fits more than one work ({', '.join(map(str, works))}); kept on its own - link it with `watch works link`"
    if conn.execute("SELECT 1 FROM pending_reconciliation WHERE kind='ambiguous-work' AND media_id=?"
                    " AND resolved_at IS NULL", (media_id,)).fetchone() is None:
        conn.execute("INSERT INTO pending_reconciliation(kind, media_id, detail, created_at) VALUES (?,?,?,?)",
                     ("ambiguous-work", media_id, detail, now_ms()))


def _refresh(conn, work_id: int) -> None:
    """Keep a work's display title / year / key in step with its oldest member (titles get refined)."""
    row = conn.execute(f"SELECT title, year FROM media WHERE work_id=? AND {ELIGIBLE} ORDER BY id LIMIT 1",
                       (work_id,)).fetchone()
    w = conn.execute("SELECT title, year, imdb_id FROM work WHERE id=?", (work_id,)).fetchone()
    if row is None or w is None or w["imdb_id"]:
        return
    if (row["title"], row["year"]) != (w["title"], w["year"]):
        conn.execute("UPDATE work SET title=?, title_key=?, year=COALESCE(?, year), updated_at=? WHERE id=?",
                     (row["title"], work_title(row["title"]) or normalize_title(row["title"]), row["year"],
                      now_ms(), work_id))


def assign(conn, media_id: int) -> int | None:
    """The work of one show-level row, linking it first if needed. None for rows that have no work
    (episodes, videos, merged records)."""
    row = conn.execute(f"SELECT * FROM media WHERE id=? AND {ELIGIBLE}", (media_id,)).fetchone()
    if row is None:
        return None
    current = row["work_id"]
    if not matchable(row["identity_key"]):
        if current is None:
            current = _new_work(conn, row)
            _set_work(conn, media_id, current)
        return current
    if current is not None:
        w = conn.execute("SELECT * FROM work WHERE id=?", (current,)).fetchone()
        alone = conn.execute("SELECT COUNT(*) FROM media WHERE work_id=?", (current,)).fetchone()[0] == 1
        if w is not None and (w["locked"] or w["imdb_id"] or w["tmdb_id"] or not alone):
            return current
    t = _title_of(conn, media_id)
    found = _candidates(conn, t, current) if t is not None and t.norm else []
    if len(found) == 1:
        target = found[0]
        _set_work(conn, media_id, target)
        conn.execute("UPDATE work SET basis=CASE basis WHEN 'single' THEN 'title' ELSE basis END, updated_at=?"
                     " WHERE id=?", (now_ms(), target))
        if current is not None:
            _drop_if_empty(conn, current)
        return target
    if len(found) > 1:
        _flag_ambiguous(conn, media_id, found)
    if current is None:
        current = _new_work(conn, row)
        _set_work(conn, media_id, current)
    else:
        _refresh(conn, current)
    return current


def show_id_of(conn, media_id: int) -> int | None:
    row = conn.execute("SELECT id, parent_id, kind FROM media WHERE id=?", (media_id,)).fetchone()
    if row is None:
        return None
    return row["parent_id"] if row["kind"] == "episode" and row["parent_id"] else row["id"]


def sync(conn, media_ids=None) -> int:
    """Link every show-level row that has no work yet, and re-check the given rows (any media ids:
    episodes count as their show). Run inside a transaction; returns how many rows were looked at."""
    ids = {r[0] for r in conn.execute(f"SELECT id FROM media WHERE work_id IS NULL AND {ELIGIBLE}")}
    for mid in media_ids or ():
        sid = show_id_of(conn, mid)
        if sid is not None:
            ids.add(sid)
    for mid in sorted(ids):                                  # oldest first: the oldest record names a work
        assign(conn, mid)
    # works whose last member was merged into another record
    conn.execute("DELETE FROM work WHERE NOT EXISTS (SELECT 1 FROM media WHERE media.work_id = work.id"
                 " AND media.parent_id IS NULL AND media.merged_into IS NULL)")
    return len(ids)


def sync_all(conn) -> int:
    """Re-check every row (unconfirmed single-row works may join a work that fits them)."""
    return sync(conn, [r[0] for r in conn.execute(f"SELECT id FROM media WHERE {ELIGIBLE}")])


def work_of(conn, media_id: int) -> int | None:
    sid = show_id_of(conn, media_id)
    if sid is None:
        return None
    row = conn.execute("SELECT work_id FROM media WHERE id=?", (sid,)).fetchone()
    return row["work_id"] if row else None


def members(conn, work_id: int) -> list[int]:
    return [r[0] for r in conn.execute(f"SELECT id FROM media WHERE work_id=? AND {ELIGIBLE} ORDER BY id", (work_id,))]


def _merge_works(conn, keep: int, gone: int, basis: str) -> None:
    now = now_ms()
    conn.execute("UPDATE media SET work_id=?, updated_at=? WHERE work_id=?", (keep, now, gone))
    g = conn.execute("SELECT * FROM work WHERE id=?", (gone,)).fetchone()
    conn.execute("UPDATE work SET basis=?, imdb_id=COALESCE(imdb_id, ?), tmdb_id=COALESCE(tmdb_id, ?),"
                 " wikidata_id=COALESCE(wikidata_id, ?), updated_at=? WHERE id=?",
                 (basis, g["imdb_id"], g["tmdb_id"], g["wikidata_id"], now, keep))
    conn.execute("DELETE FROM work WHERE id=?", (gone,))
    kv_set(conn, MOVED_KEY.format(gone), keep)               # old film-page links keep working


def moved_to(conn, work_id: int) -> int | None:
    """Where a work that was merged away went (following several merges), or None."""
    from .db import kv_get
    seen = set()
    nxt = kv_get(conn, MOVED_KEY.format(work_id))
    while nxt is not None and int(nxt) not in seen:
        seen.add(int(nxt))
        if conn.execute("SELECT 1 FROM work WHERE id=?", (int(nxt),)).fetchone():
            return int(nxt)
        nxt = kv_get(conn, MOVED_KEY.format(int(nxt)))
    return None


def set_external_ids(conn, work_id: int, *, imdb_id=None, tmdb_id=None, wikidata_id=None,
                     title=None, year=None, note="matched") -> int:
    """Record what identifying a work found; returns the work id afterwards. Another work with the
    same IMDb id is the same film: the two merge into the older one, unless a person decided either
    grouping (then both keep the id and stay apart)."""
    now = now_ms()
    w = conn.execute("SELECT * FROM work WHERE id=?", (work_id,)).fetchone()
    if w is None:
        return work_id
    if not imdb_id and not tmdb_id and not wikidata_id:
        conn.execute("UPDATE work SET identified_at=?, identify_note=?, updated_at=? WHERE id=?",
                     (now, note, now, work_id))
        return work_id
    conn.execute("UPDATE work SET imdb_id=COALESCE(?, imdb_id), tmdb_id=COALESCE(?, tmdb_id),"
                 " wikidata_id=COALESCE(?, wikidata_id), title=COALESCE(?, title), year=COALESCE(?, year),"
                 " identified_at=?, identify_note=?, updated_at=? WHERE id=?",
                 (imdb_id, tmdb_id, wikidata_id, title, year, now, note, now, work_id))
    if title:
        conn.execute("UPDATE work SET title_key=? WHERE id=?", (work_title(title), work_id))
    if not imdb_id:
        return work_id
    for other in conn.execute("SELECT id, locked FROM work WHERE imdb_id=? AND kind=? AND id != ? ORDER BY id",
                              (imdb_id, w["kind"], work_id)).fetchall():
        mine = conn.execute("SELECT locked FROM work WHERE id=?", (work_id,)).fetchone()
        if other["locked"] or mine["locked"]:
            continue
        keep, gone = sorted((work_id, other["id"]))
        _merge_works(conn, keep, gone, "external-id")
        work_id = keep
    return work_id


def split(conn, media_id: int) -> int:
    """Take one row out of its work into a work of its own that is never regrouped automatically."""
    sid = show_id_of(conn, media_id)
    row = conn.execute(f"SELECT * FROM media WHERE id=? AND {ELIGIBLE}", (sid,)).fetchone()
    if row is None:
        raise ValueError(f"media {media_id} is not a film or show record")
    old = row["work_id"]
    new = _new_work(conn, row, basis="user", locked=True)
    _set_work(conn, sid, new)
    if old is not None:
        _drop_if_empty(conn, old)
        if old is not None and conn.execute("SELECT 1 FROM work WHERE id=?", (old,)).fetchone():
            conn.execute("UPDATE work SET locked=1, basis='user', updated_at=? WHERE id=?", (now_ms(), old))
            _refresh(conn, old)
    return new


def link(conn, media_id: int, work_id: int) -> int:
    """A person says this row is that work."""
    sid = show_id_of(conn, media_id)
    row = conn.execute(f"SELECT * FROM media WHERE id=? AND {ELIGIBLE}", (sid,)).fetchone()
    w = conn.execute("SELECT * FROM work WHERE id=?", (work_id,)).fetchone()
    if row is None or w is None:
        raise ValueError("unknown record or work")
    if w["kind"] != work_kind(row["kind"]):
        raise ValueError(f"a {work_kind(row['kind'])} cannot join a {w['kind']}")
    old = row["work_id"]
    _set_work(conn, sid, work_id)
    conn.execute("UPDATE work SET locked=1, basis='user', updated_at=? WHERE id=?", (now_ms(), work_id))
    conn.execute("UPDATE pending_reconciliation SET resolved_at=? WHERE kind='ambiguous-work' AND media_id=?"
                 " AND resolved_at IS NULL", (now_ms(), sid))
    if old is not None and old != work_id:
        _drop_if_empty(conn, old)
    return work_id


# ---------------------------------------------------------------------------
# a read-only snapshot for listings

class Works:
    """Show-level records grouped into works (a snapshot of the database).

    Built from media.work_id; a row that has no work yet (a writer that has not
    linked it) is grouped in memory by the same rules, without writing. Given
    only `titles` (tests of the rules), everything is grouped by the rules."""

    def __init__(self, titles: list[Title], work_ids: dict[int, int | None] | None = None):
        self.titles = {t.id: t for t in titles}
        self.work_ids: dict[int, int] = {}
        self.imdb: dict[int, str] = {}                     # work id -> IMDb id, where identified
        groups: dict[int, list[Title]] = {}
        loose = []
        for t in sorted(titles, key=lambda x: x.id):
            wid = (work_ids or {}).get(t.id)
            if wid is None:
                loose.append(t)
            else:
                groups.setdefault(wid, []).append(t)
                self.work_ids[t.id] = wid
        virtual = -1
        for t in loose:                                    # the same rule as assign(), in memory
            found = [w for w, ms in groups.items() if ms[0].kind == t.kind and ms[0].norm == t.norm and fits(t, ms)]
            if len(found) == 1:
                groups[found[0]].append(t)
                if found[0] > 0:
                    self.work_ids[t.id] = found[0]
            else:
                groups[virtual] = [t]
                virtual -= 1
        self._members: dict[int, list[int]] = {}
        self._root: dict[int, int] = {}
        for ms in groups.values():
            ids = sorted(m.id for m in ms)
            for i in ids:
                self._members[i] = ids
                self._root[i] = ids[0]                     # the oldest record names the work

    @classmethod
    def load(cls, conn) -> "Works":
        titles = _titles(conn)
        work_ids = {r[0]: r[1] for r in conn.execute(f"SELECT id, work_id FROM media WHERE {ELIGIBLE}")}
        w = cls(list(titles.values()), work_ids)
        w.imdb = {r[0]: r[1] for r in conn.execute("SELECT id, imdb_id FROM work WHERE imdb_id IS NOT NULL")}
        return w

    def root(self, show_id: int) -> int:
        return self._root.get(show_id, show_id)

    def members(self, show_id: int) -> list[int]:
        """Every show-level record of the work, oldest first (just [show_id] when it stands alone)."""
        return list(self._members.get(show_id, [show_id]))

    def work_id(self, show_id: int) -> int | None:
        return self.work_ids.get(show_id)

    def find(self, t: Title) -> list[int]:
        """The records of the work a title belongs to - e.g. one opened on 4KHDHub but never played there."""
        seen, out = set(), []
        for x in self.titles.values():
            if x.id == t.id or x.id in seen or not same_work(t, x):
                continue
            ms = self.members(x.id)
            seen.update(ms)
            if fits(t, [self.titles[m] for m in ms if m in self.titles]):
                out.append(ms)
        return out[0] if len(out) == 1 else []

    # ------------------------------------------------------------ grouping keys for library rows
    def show_key(self, row) -> str:
        """One key per logical show: a film, or a series with all its episodes, across sources."""
        row = dict(row)
        sid = row.get("parent_id") or row["id"]
        return f"w{self.root(sid)}" if sid in self.titles else f"m{sid}"

    def item_key(self, row) -> str:
        """One key per logical film or episode across sources (History rows)."""
        row = dict(row)
        if row.get("parent_id") in self.titles and row.get("kind") == "episode":
            return f"w{self.root(row['parent_id'])}:s{row['season_number'] or 0}e{int(row['episode_number'] or 0)}"
        if row["id"] in self.titles:
            return f"w{self.root(row['id'])}"
        return f"m{row['id']}"
