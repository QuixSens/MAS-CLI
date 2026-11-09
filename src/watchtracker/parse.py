"""Local-first media identity hints from file names and folder names.

Deliberately conservative: it extracts what a name states (title, year,
season/episode, an anime-style absolute episode) and nothing it would have to
guess. The result carries a confidence that the resolver uses to decide
whether a match is automatic or provisional.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

VIDEO_EXTS = {
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".webm", ".ts", ".m2ts", ".mts",
    ".flv", ".mpg", ".mpeg", ".ogv", ".3gp", ".vob", ".rmvb", ".divx", ".m3u8",
}

# Tokens that end the title portion of a release name.
_JUNK = re.compile(
    r"""(?ix)\b(
        2160p|1080p|1080i|720p|576p|480p|360p|4k|uhd|hdr10?\+?|hdr|dv|dolby\s*vision|
        x264|x265|h\.?264|h\.?265|hevc|avc|av1|xvid|divx|10bit|8bit|hi10p?|
        web[\-\s.]?dl|web[\-\s.]?rip|webrip|web|bluray|blu[\-\s.]?ray|bdrip|brrip|bd|dvdrip|dvd|hdtv|hdrip|remux|
        aac(2\.0|5\.1)?|ac3|eac3|ddp?(5\.1|2\.0)?|dts(-hd)?|truehd|atmos|flac|opus|mp3|
        proper|repack|extended|unrated|remastered|directors?\.?cut|imax|
        multi|dual[\-\s.]?audio|subbed|dubbed|eng|vostfr|nf|amzn|dsnp|hmax|atvp
    )\b""")

_SXXEYY = re.compile(r"(?i)\bS(?P<s>\d{1,2})[\s._-]*E(?P<e>\d{1,4})(?:[\s._-]*E?(?P<e2>\d{1,4}))?\b")
_NXNN = re.compile(r"(?i)\b(?P<s>\d{1,2})x(?P<e>\d{2,3})\b")
_ANIME = re.compile(
    r"^\s*\[(?P<group>[^\]]+)\]\s*(?P<title>.+?)\s*(?:-|–|_)\s*(?:E|EP|Ep)?(?P<ep>\d{1,4}(?:\.\d)?)(?:v\d)?\b(?P<rest>.*)$")
_EP_ONLY = re.compile(r"(?i)^(?:episode|ep|e)[\s._-]*(?P<e>\d{1,4})\b")
_SEASON_DIR = re.compile(r"(?i)^(?:season|series|s)[\s._-]*(?P<s>\d{1,2})$")
_YEAR = re.compile(r"(?<!\d)(?P<y>(?:19|20)\d{2})(?!\d)")


@dataclass
class ParsedName:
    title: str = ""
    year: int | None = None
    season: int | None = None
    episode: float | None = None
    kind: str = "video"          # movie | episode | video
    category: str = "other"      # anime | tv | film | other
    confidence: float = 0.3
    notes: list[str] = field(default_factory=list)


def normalize_title(title: str) -> str:
    t = unicodedata.normalize("NFKD", title)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.lower().replace("&", " and ")
    t = re.sub(r"['’`]", "", t)
    t = re.sub(r"[^\w]+", " ", t, flags=re.UNICODE)
    t = re.sub(r"_+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _clean(text: str) -> str:
    text = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", text)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\s+-\s*$", "", text)
    text = re.sub(r"\(\s*\)", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -_.")


def _cut_junk(text: str) -> str:
    m = _JUNK.search(text)
    return text[: m.start()] if m else text


def parse_path(path: str) -> ParsedName:
    p = PureWindowsPath(path) if ("\\" in path or re.match(r"^[A-Za-z]:", path)) else PureWindowsPath(path.replace("/", "\\"))
    stem = p.stem if p.suffix.lower() in VIDEO_EXTS or p.suffix else p.name
    parents = [x for x in p.parts[:-1]][::-1]
    out = parse_name(stem)
    # "Show\Season 2\Episode 03.mkv", "Show\S02\03 - Name.mkv"
    if (not out.title or out.title.lower() in ("episode", "ep")) and parents:
        season = out.season
        show = None
        for d in parents[:3]:
            m = _SEASON_DIR.match(d.strip())
            if m:
                season = season or int(m.group("s"))
                continue
            show = _clean(_cut_junk(_clean(d)))
            break
        if show:
            out.title = show
            out.season = season
            if out.episode is not None:
                out.kind = "episode"
                out.category = "tv" if out.category == "other" else out.category
                out.confidence = 0.6
                out.notes.append("title from folder name")
    return out


def parse_name(stem: str) -> ParsedName:
    res = ParsedName()
    name = stem.strip()

    m = _ANIME.match(name)
    if m and not _SXXEYY.search(name):
        title = _clean(_cut_junk(m.group("title")))
        if title:
            res.title = title
            res.episode = float(m.group("ep"))
            res.kind = "episode"
            res.category = "anime"
            res.confidence = 0.7
            res.notes.append(f"fansub-style name, group {m.group('group').strip()}")
            y = _YEAR.search(m.group("title"))
            if y and y.start() > 0:
                res.year = int(y.group("y"))
            return res

    spaced = re.sub(r"[._]+", " ", name)

    m = _SXXEYY.search(spaced) or _NXNN.search(spaced)
    if m:
        before = spaced[: m.start()]
        yr = None
        ym = None
        for ym in _YEAR.finditer(before):
            pass
        if ym and ym.start() > 0:
            yr = int(ym.group("y"))
            before = before[: ym.start()]
        res.title = _clean(_cut_junk(before))
        res.year = yr
        res.season = int(m.group("s"))
        res.episode = float(m.group("e"))
        res.kind = "episode"
        res.category = "tv"
        res.confidence = 0.75 if res.title else 0.4
        return res

    m = _EP_ONLY.match(spaced)
    if m:
        res.episode = float(m.group("e"))
        res.kind = "episode"
        res.confidence = 0.3
        return res

    # Movie-style: "Title (2010) ..." or "Title.2010.1080p..."
    years = list(_YEAR.finditer(spaced))
    for ym in reversed(years):
        if ym.start() == 0:
            continue
        before = spaced[: ym.start()]
        title = _clean(_cut_junk(before.rstrip(" ([")))
        if title:
            res.title = title
            res.year = int(ym.group("y"))
            res.kind = "movie"
            res.category = "film"
            res.confidence = 0.7
            return res

    title = _clean(_cut_junk(spaced))
    res.title = title or _clean(spaced)
    res.kind = "video"
    res.confidence = 0.35 if res.title else 0.1
    return res
