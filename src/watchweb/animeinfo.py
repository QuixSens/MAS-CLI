"""The anime page's catalogue half: identity, community ratings, credits, relations (see docs\\ANIME.md).

Sources, and what each one is trusted for:

  AniList (no key; the app's anime identity)   titles, format, status, dates, season, episodes, synopsis,
                                               genres, tags, studios, staff, characters with their Japanese
                                               and English voice actors, relations, recommendations, the
                                               main studio's other works, trailer, official / streaming
                                               links, artwork; its own score, score distribution, rankings,
                                               popularity and favourites
  Kitsu (no key)                               its own average rating, rank and member count; the age
                                               rating and its guide (AniList has only an adult flag).
                                               Reached through Kitsu's own mapping from the AniList (else
                                               MAL) id - never a title search
  MyAnimeList (optional Client ID)             its own score, rank, popularity and member counts, through
                                               the official API v2 only (MAL's API agreement forbids any
                                               other way, so unofficial mirrors such as Jikan are not used)

Nothing here guesses: other sites are reached by ids AniList or Kitsu publish, each rating keeps its own
scale and source, a missing rating is "unavailable" (never 0), and there is no combined score - three
communities of very different sizes and rating habits (AniList's score is weighted, MAL's and Kitsu's are
plain means, on 100 / 10 / 100-point scales) do not average into anything more useful than the three
numbers side by side.

AniList answers once per page (one GraphQL request, the in-memory client's coalescing and backoff); the
answer is also kept in cache\\web\\meta\\metadata.db so the page still shows (marked stale) when AniList is
down or the website restarted offline - for up to STALE_MAX_S, as the AniList client. Kitsu and MAL go
through MetadataService (cached on disk, per-host backoff, three requests at a time). A failing provider
becomes a note on the page, never an error of the page.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.parse

from .anilist import STALE_MAX_S, AniListError, clean_synopsis, preferred_title
from .metadata import MetadataService, Stale

log = logging.getLogger("watchweb.animeinfo")

TTL_INFO = 6 * 3600
DAY = 86400
KITSU = "https://kitsu.app/api/edge"
MAL = "https://api.myanimelist.net/v2"

_NODE = "id idMal type format status title { romaji english native } coverImage { large } seasonYear episodes"
Q_INFO = f"""
query Info($id: Int) {{
  Media(id: $id, type: ANIME) {{
    id idMal
    title {{ romaji english native }}
    synonyms format status(version: 2) source(version: 3) countryOfOrigin isAdult
    episodes duration season seasonYear
    startDate {{ year month day }} endDate {{ year month day }}
    description(asHtml: false)
    coverImage {{ extraLarge large }} bannerImage
    genres
    tags {{ name rank isMediaSpoiler isGeneralSpoiler category }}
    averageScore meanScore popularity favourites
    rankings {{ rank type allTime season year format context }}
    stats {{ scoreDistribution {{ score amount }} }}
    nextAiringEpisode {{ episode airingAt }}
    trailer {{ id site }}
    externalLinks {{ site url type language isDisabled }}
    studios {{ edges {{ isMain node {{ id name isAnimationStudio }} }} }}
    mainStudios: studios(isMain: true) {{ nodes {{ id name isAnimationStudio
      media(sort: POPULARITY_DESC, perPage: 16, isMain: true) {{ nodes {{ {_NODE} }} }} }} }}
    staff(sort: [RELEVANCE, ID], perPage: 40) {{ edges {{ role node {{ id name {{ full native }} image {{ medium }} }} }} }}
    characters(sort: [ROLE, RELEVANCE, ID], perPage: 12) {{ edges {{ role node {{ id name {{ full native }} image {{ medium }} }}
      voiceActors(sort: [RELEVANCE, ID]) {{ id name {{ full native }} image {{ medium }} languageV2 }} }} }}
    relations {{ edges {{ relationType(version: 2) node {{ {_NODE} }} }} }}
    recommendations(sort: [RATING_DESC, ID], perPage: 16) {{ nodes {{ rating mediaRecommendation {{ {_NODE} }} }} }}
  }}
}}"""

FORMATS = {"TV": "TV", "TV_SHORT": "TV short", "MOVIE": "Movie", "SPECIAL": "Special", "OVA": "OVA", "ONA": "ONA",
           "MUSIC": "Music video", "MANGA": "Manga", "NOVEL": "Light novel", "ONE_SHOT": "One-shot"}
STATUSES = {"FINISHED": "Finished", "RELEASING": "Airing", "NOT_YET_RELEASED": "Not yet aired",
            "CANCELLED": "Cancelled", "HIATUS": "On hiatus"}
SOURCES = {"ORIGINAL": "Original", "MANGA": "Manga", "LIGHT_NOVEL": "Light novel", "VISUAL_NOVEL": "Visual novel",
           "VIDEO_GAME": "Video game", "NOVEL": "Novel", "DOUJINSHI": "Doujinshi", "ANIME": "Anime", "WEB_NOVEL": "Web novel",
           "LIVE_ACTION": "Live action", "GAME": "Game", "COMIC": "Comic", "MULTIMEDIA_PROJECT": "Multimedia project",
           "PICTURE_BOOK": "Picture book", "OTHER": "Other"}
RELATION_LABEL = {"PREQUEL": "Prequel", "SEQUEL": "Sequel", "PARENT": "Main story", "SIDE_STORY": "Side story",
                  "SPIN_OFF": "Spin-off", "ALTERNATIVE": "Alternative version", "SUMMARY": "Summary",
                  "COMPILATION": "Compilation", "CONTAINS": "Contains", "CHARACTER": "Shares characters",
                  "OTHER": "Related", "SOURCE": "Source", "ADAPTATION": "Adaptation"}
# Rails in display order; an anime appears once, in the first rail that has it.
RELATION_GROUPS = (("order", "Story order", ("PREQUEL", "SEQUEL")),
                   ("side", "Side stories & spin-offs", ("PARENT", "SIDE_STORY", "SPIN_OFF")),
                   ("alternative", "Alternative versions", ("ALTERNATIVE",)),
                   ("recap", "Recaps & compilations", ("SUMMARY", "COMPILATION", "CONTAINS")),
                   ("other", "Other related", ("CHARACTER", "OTHER", "SOURCE", "ADAPTATION")))
# Staff worth naming, in the order they are shown; everyone else is left out (the page links to AniList).
KEY_ROLES = (("Original Creator", "Original creator"), ("Director", "Director"), ("Series Composition", "Series composition"),
             ("Script", "Screenplay"), ("Screenplay", "Screenplay"), ("Character Design", "Character design"),
             ("Chief Animation Director", "Chief animation director"), ("Music", "Music"), ("Sound Director", "Sound director"),
             ("Art Director", "Art director"), ("Director of Photography", "Director of photography"))
STREAMING_MAX = 8
_YT = re.compile(r"[\w-]{6,20}")
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


# ---------------------------------------------------------------------------- pure shaping

def _int(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _date(d) -> str | None:
    """AniList's fuzzy date -> 'YYYY-MM-DD', 'YYYY-MM' or 'YYYY' (as precise as it is known)."""
    d = d or {}
    y, m, day = _int(d.get("year")), _int(d.get("month")), _int(d.get("day"))
    if not y:
        return None
    return f"{y:04d}-{m:02d}-{day:02d}" if m and day else (f"{y:04d}-{m:02d}" if m else f"{y:04d}")


def synopsis(text: str | None) -> str | None:
    """AniList's description without markup and without its spoiler blocks (~!...!~)."""
    if not text:
        return None
    return clean_synopsis(re.sub(r"~!.*?!~", "", text, flags=re.S)) or None


def safe_url(url) -> str | None:
    """An external link as AniList lists it, only if it is a plain https URL."""
    if not isinstance(url, str) or len(url) > 500:
        return None
    try:
        u = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if u.scheme != "https" or not u.hostname or u.username or u.password or any(c in url for c in "\r\n\t <>\"'"):
        return None
    return url.strip()


def trailer(t) -> dict | None:
    """AniList's trailer, YouTube only (ids arrive with stray whitespace; anything else is dropped)."""
    t = t or {}
    vid = (t.get("id") or "").strip() if isinstance(t.get("id"), str) else ""
    if (t.get("site") or "").lower() != "youtube" or not _YT.fullmatch(vid):
        return None
    return {"url": f"https://www.youtube.com/watch?v={vid}", "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "site": "YouTube", "source": "AniList"}


def titles(m: dict) -> dict:
    t = m.get("title") or {}
    shown = preferred_title(m)
    names = {shown, t.get("romaji"), t.get("english"), t.get("native")}
    aka = [s for s in dict.fromkeys(x.strip() for x in m.get("synonyms") or [] if isinstance(x, str) and x.strip())
           if s not in names][:8]
    return {"display": shown, "romaji": t.get("romaji"), "english": t.get("english"), "native": t.get("native"), "aka": aka}


def _name(v) -> str | None:
    return v.strip() or None if isinstance(v, str) else None


def staff(edges) -> list[dict]:
    """The key credits (KEY_ROLES), one entry per person with all of their key roles, in role order."""
    order = {r: i for i, (r, _) in enumerate(KEY_ROLES)}
    label = dict(KEY_ROLES)
    people: dict[int, dict] = {}
    for e in edges or []:
        node, role = e.get("node") or {}, (e.get("role") or "").strip()
        base = re.sub(r"\s*\(.*\)$", "", role)               # "Script (eps 1-3)" -> "Script"
        if base not in order or not _int(node.get("id")):
            continue
        p = people.setdefault(node["id"], {"id": node["id"], "name": _name((node.get("name") or {}).get("full")),
                                           "native": (node.get("name") or {}).get("native"),
                                           "image": (node.get("image") or {}).get("medium"), "roles": [], "_o": order[base]})
        if label[base] not in p["roles"]:
            p["roles"].append(label[base])
        p["_o"] = min(p["_o"], order[base])
    out = sorted((p for p in people.values() if p["name"]), key=lambda p: (p["_o"], p["name"]))
    return [{k: v for k, v in p.items() if k != "_o"} for p in out][:12]


def characters(edges) -> list[dict]:
    def actor(v):
        return {"id": v.get("id"), "name": _name((v.get("name") or {}).get("full")), "native": (v.get("name") or {}).get("native"),
                "image": (v.get("image") or {}).get("medium")} if v else None
    out = []
    for e in edges or []:
        node = e.get("node") or {}
        vas = e.get("voiceActors") or []
        ja = next((v for v in vas if v.get("languageV2") == "Japanese"), None)
        en = next((v for v in vas if v.get("languageV2") == "English"), None)
        name = _name((node.get("name") or {}).get("full"))
        if name:
            out.append({"id": node.get("id"), "name": name, "native": (node.get("name") or {}).get("native"),
                        "role": (e.get("role") or "").title() or None, "image": (node.get("image") or {}).get("medium"),
                        "japanese": actor(ja), "english": actor(en)})
    return out


def studios(m: dict) -> dict:
    edges = (m.get("studios") or {}).get("edges") or []
    animation = [e["node"]["name"] for e in edges if e.get("isMain") and (e.get("node") or {}).get("isAnimationStudio")]
    others = [e["node"]["name"] for e in edges if (e.get("node") or {}).get("name") and e["node"]["name"] not in animation]
    return {"animation": list(dict.fromkeys(animation)), "producers": list(dict.fromkeys(others))[:8]}


def links(m: dict, kitsu_slug: str | None) -> dict:
    aid, mal = m.get("id"), _int(m.get("idMal"))
    ext = [x for x in m.get("externalLinks") or [] if not x.get("isDisabled")]
    official = next((u for x in ext if x.get("type") == "INFO" and (x.get("site") or "").lower() == "official site"
                     and (u := safe_url(x.get("url")))), None)
    streaming, seen = [], set()
    for x in ext:
        u = safe_url(x.get("url"))
        site = (x.get("site") or "").strip()
        if x.get("type") == "STREAMING" and u and site and site.lower() not in seen:
            seen.add(site.lower())
            streaming.append({"site": site[:40], "url": u, "language": x.get("language") or None})
    return {"anilist": f"https://anilist.co/anime/{aid}", "mal": f"https://myanimelist.net/anime/{mal}" if mal else None,
            "kitsu": f"https://kitsu.app/anime/{kitsu_slug}" if kitsu_slug and _SLUG.fullmatch(kitsu_slug) else None,
            "official": official, "streaming": streaming[:STREAMING_MAX]}


def tags(m: dict) -> dict:
    ts = [t for t in m.get("tags") or [] if t.get("name")]
    shown = [t["name"] for t in sorted(ts, key=lambda t: -(t.get("rank") or 0))
             if not t.get("isMediaSpoiler") and not t.get("isGeneralSpoiler") and (t.get("rank") or 0) >= 60][:10]
    return {"items": shown, "hidden_spoilers": sum(1 for t in ts if t.get("isMediaSpoiler") or t.get("isGeneralSpoiler"))}


def _node(n: dict, lib: set[int]) -> dict:
    is_anime = n.get("type") == "ANIME"
    aid = _int(n.get("id"))
    return {"anilist": aid if is_anime else None, "type": n.get("type"), "format": FORMATS.get(n.get("format") or ""),
            "title": preferred_title(n), "year": _int(n.get("seasonYear")) or None,
            "poster": (n.get("coverImage") or {}).get("large"), "episodes": _int(n.get("episodes")),
            "status": STATUSES.get(n.get("status") or ""), "in_library": bool(is_anime and aid in lib),
            # manga / novels open on AniList; anime open here
            "url": None if is_anime else (f"https://anilist.co/{(n.get('type') or 'manga').lower()}/{aid}" if aid else None)}


def relations(m: dict, lib: set[int]) -> dict:
    """{"order": [prequels..., sequels...], "groups": [...], "source": [...], "recommendations": [...],
    "studio": {...}} - each anime once (the first place it belongs), never the page's own."""
    seen = {m.get("id")}
    edges = [e for e in (m.get("relations") or {}).get("edges") or [] if _int((e.get("node") or {}).get("id"))]
    source = []
    for e in edges:                          # source material: manga / novels this anime adapts
        n = e["node"]
        if n.get("type") == "MANGA" and n["id"] not in {s["id"] for s in source}:
            source.append({**_node(n, lib), "id": n["id"], "relation": RELATION_LABEL.get(e.get("relationType"), "Related")})
    groups = []
    for key, title, types in RELATION_GROUPS:
        items = []
        for e in edges:
            n = e["node"]
            if n.get("type") != "ANIME" or e.get("relationType") not in types or n["id"] in seen:
                continue
            seen.add(n["id"])
            items.append({**_node(n, lib), "relation": RELATION_LABEL.get(e.get("relationType"), "Related")})
        if key == "order":                   # prequels before sequels, each in release order
            items.sort(key=lambda i: (i["relation"] != "Prequel", i["year"] or 9999))
        if items:
            groups.append({"kind": key, "title": title, "items": items[:16]})
    recs = []
    for r in (m.get("recommendations") or {}).get("nodes") or []:
        n = r.get("mediaRecommendation") or {}
        if n.get("type") == "ANIME" and _int(n.get("id")) and n["id"] not in seen and (_int(r.get("rating")) or 0) > 0:
            seen.add(n["id"])
            recs.append({**_node(n, lib), "votes": r["rating"]})
    main = [s for s in (m.get("mainStudios") or {}).get("nodes") or [] if s.get("name")]
    main_ids = {(e.get("node") or {}).get("id") for e in (m.get("studios") or {}).get("edges") or [] if e.get("isMain")}
    pick = next((s for s in main if s.get("isAnimationStudio") and s.get("id") in main_ids), None)
    studio = None
    if pick:
        items = []
        for n in (pick.get("media") or {}).get("nodes") or []:
            if n.get("type") == "ANIME" and _int(n.get("id")) and n["id"] not in seen:
                seen.add(n["id"])
                items.append(_node(n, lib))
        if items:
            studio = {"name": pick["name"], "items": items[:12]}
    order = next((g["items"] for g in groups if g["kind"] == "order"), [])
    return {"order": order, "groups": groups, "source": source[:8], "recommendations": recs[:12], "studio": studio}


def _unavailable(label, note, url=None):
    return {"status": "unavailable", "label": label, "value": None, "scale": None, "display": None, "votes": None,
            "members": None, "rank": None, "popularity_rank": None, "favourites": None, "distribution": None,
            "rankings": [], "via": None, "url": url, "as_of": None, "stale": False, "note": note}


def _ok(label, value, scale, via, url, **kw):
    disp = f"{value:g}%" if scale == 100 else f"{value:.2f}".rstrip("0").rstrip(".") + f"/{scale:g}"
    return {**_unavailable(label, None, url), "status": "ok", "value": value, "scale": scale, "display": disp,
            "via": via, **kw}


def anilist_rating(m: dict, as_of: int | None, stale: bool) -> dict:
    url = f"https://anilist.co/anime/{m.get('id')}"
    dist = [{"score": d["score"], "amount": d["amount"]} for d in (m.get("stats") or {}).get("scoreDistribution") or []
            if _int(d.get("score")) and _int(d.get("amount")) is not None]
    dist.sort(key=lambda d: d["score"])
    ranks = []
    for r in m.get("rankings") or []:
        if not _int(r.get("rank")) or r.get("type") not in ("RATED", "POPULAR"):
            continue
        when = "all time" if r.get("allTime") else " ".join(str(x).title() for x in (r.get("season"), r.get("year")) if x)
        ranks.append({"rank": r["rank"], "type": r["type"], "all_time": bool(r.get("allTime")),
                      "text": f"#{r['rank']} {'highest rated' if r['type'] == 'RATED' else 'most popular'} {when}".strip()})
    ranks.sort(key=lambda r: (not r["all_time"], r["type"] != "RATED"))
    rated = next((r["rank"] for r in ranks if r["all_time"] and r["type"] == "RATED"), None)
    popular = next((r["rank"] for r in ranks if r["all_time"] and r["type"] == "POPULAR"), None)
    avg = _int(m.get("averageScore"))
    common = dict(members=_int(m.get("popularity")), favourites=_int(m.get("favourites")), rankings=ranks[:4],
                  rank=rated, popularity_rank=popular, as_of=as_of, stale=stale)
    if avg is None:
        return {**_unavailable("AniList", "AniList shows no score yet (too few ratings, or not aired).", url), **common,
                "distribution": dist or None}
    return _ok("AniList", float(avg), 100.0, "AniList API", url, votes=sum(d["amount"] for d in dist) or None,
               distribution=dist or None, mean=_int(m.get("meanScore")),
               note="Weighted average of AniList members' scores.", **common)


def mal_rating(d: dict | None, idmal: int | None, configured: bool, as_of: int | None, stale: bool) -> dict:
    url = f"https://myanimelist.net/anime/{idmal}" if idmal else None
    if not idmal:
        return _unavailable("MyAnimeList", "AniList lists no MyAnimeList entry for this anime.")
    if not configured:
        return _unavailable("MyAnimeList", "MyAnimeList's score needs a free MAL API Client ID (config\\metadata.toml); "
                            "its API agreement allows no other way to show it.", url)
    if not d:
        return {**_unavailable("MyAnimeList", "MyAnimeList could not be asked just now.", url), "stale": stale}
    mean = d.get("mean")
    common = dict(members=_int(d.get("num_list_users")), rank=_int(d.get("rank")), popularity_rank=_int(d.get("popularity")),
                  as_of=as_of, stale=stale)
    if not isinstance(mean, (int, float)) or isinstance(mean, bool) or not 0 < mean <= 10:
        return {**_unavailable("MyAnimeList", "MyAnimeList shows no score yet.", url), **common}
    return _ok("MyAnimeList", round(float(mean), 2), 10.0, "MyAnimeList API", url,
               votes=_int(d.get("num_scoring_users")), note="Mean of MyAnimeList members' scores.", **common)


def kitsu_rating(k: dict | None, failed: bool, as_of: int | None, stale: bool) -> dict:
    a = (k or {}).get("attributes") or {}
    slug = a.get("slug") if isinstance(a.get("slug"), str) and _SLUG.fullmatch(a.get("slug") or "") else None
    url = f"https://kitsu.app/anime/{slug}" if slug else None
    if not k:
        return {**_unavailable("Kitsu", "Kitsu could not be asked just now." if failed else
                               "Kitsu has no entry mapped to this anime.", url), "stale": stale}
    try:
        avg = float(a.get("averageRating")) if a.get("averageRating") not in (None, "") else None
    except (TypeError, ValueError):
        avg = None
    common = dict(members=_int(a.get("userCount")), favourites=_int(a.get("favoritesCount")), rank=_int(a.get("ratingRank")),
                  popularity_rank=_int(a.get("popularityRank")), as_of=as_of, stale=stale)
    if avg is None or not 0 < avg <= 100:
        return {**_unavailable("Kitsu", "Kitsu shows no rating yet.", url), **common}
    return _ok("Kitsu", round(avg, 1), 100.0, "Kitsu API", url, note="Average of Kitsu members' ratings.", **common)


def age_rating(m: dict, k: dict | None) -> dict | None:
    a = (k or {}).get("attributes") or {}
    code = a.get("ageRating") if a.get("ageRating") in ("G", "PG", "R", "R18") else None
    guide = a.get("ageRatingGuide") if isinstance(a.get("ageRatingGuide"), str) else None
    guide = None if guide and guide.strip().isdigit() else guide      # a bare "13" says nothing the code doesn't
    if code:
        return {"rating": code, "guide": (guide or "").strip()[:80] or None, "source": "Kitsu", "adult": bool(m.get("isAdult"))}
    if m.get("isAdult"):
        return {"rating": "18+", "guide": None, "source": "AniList", "adult": True}
    return None


# ---------------------------------------------------------------------------- service

class AnimeInfo:
    def __init__(self, anilist, metadata: MetadataService, images):
        self.anilist, self.md, self.images = anilist, metadata, images

    # ------------------------------------------------------------ AniList (async client + disk copy)
    async def _anilist(self, aid: int, problems: list) -> tuple[dict, int, bool]:
        """(media, fetched_at ms, stale). The live answer is copied to disk; when AniList cannot answer, the
        copy (if younger than STALE_MAX_S) is used and marked stale. 404 -> LookupError."""
        key = f"anilist-info:{aid}"
        try:
            d = await self.anilist.info(aid, Q_INFO, TTL_INFO)
        except AniListError as e:
            hit = await asyncio.to_thread(self.md.cache.get, key)
            if e.status != 404 and hit and hit[0] and time.time() - hit[1] <= STALE_MAX_S:
                problems.append({"provider": "AniList", "error": str(e), "stale": True})
                return hit[0], int(hit[1] * 1000), True
            if e.status == 404:
                raise LookupError(aid) from None
            raise
        m = d.get("Media")
        if not m:
            raise LookupError(aid)
        hit = await asyncio.to_thread(self.md.cache.get, key)
        if not hit or hit[0] != m:
            await asyncio.to_thread(self.md.cache.put, key, m)
            hit = (m, time.time(), True)
        return m, int(hit[1] * 1000), False

    # ------------------------------------------------------------ Kitsu / MAL (sync, MetadataService)
    def kitsu(self, aid: int, idmal: int | None, problems: list) -> tuple[dict | None, bool]:
        """Kitsu's anime entry by Kitsu's own mapping of the AniList id (else the MAL id). (entry, failed)."""
        fields = "averageRating,ratingRank,popularityRank,userCount,favoritesCount,ageRating,ageRatingGuide,slug,subtype"
        failed = False
        for site, ext in (("anilist/anime", aid), ("myanimelist/anime", idmal)):
            if not ext:
                continue
            url = (f"{KITSU}/mappings?" + urllib.parse.urlencode({"filter[externalSite]": site, "filter[externalId]": ext,
                                                                  "include": "item", "fields[anime]": fields}))

            def fetch(url=url):
                r = self.md._json(url, {"Accept": "application/vnd.api+json"})
                items = [i for i in r.get("included") or [] if i.get("type") == "anime" and isinstance(i.get("attributes"), dict)]
                return items[0] if len(items) == 1 else None          # none, or more than one: not a verified match
            try:
                hit = self.md.cached("kitsu", f"{site}:{ext}", fetch)
            except Stale as s:
                problems.append({"provider": "Kitsu", "error": str(s.error), "stale": s.value is not None})
                hit, failed = s.value, s.value is None
            if hit:
                return hit, False
        return None, failed

    def mal(self, idmal: int | None, problems: list) -> dict | None:
        cid = self.md.keys.mal_client_id
        if not cid or not idmal:
            return None
        return self.md.soft("mal", str(idmal), lambda: self.md._json(
            f"{MAL}/anime/{int(idmal)}?fields=mean,rank,popularity,num_list_users,num_scoring_users",
            {"X-MAL-CLIENT-ID": cid}), problems, "MyAnimeList")

    def _as_of(self, kind: str, key: str) -> int | None:
        hit = self.md.cache.get(f"{kind}:{key}")
        return int(hit[1] * 1000) if hit else None

    # ------------------------------------------------------------ the page
    async def info(self, aid: int, library: set[int]) -> dict:
        problems: list = []
        m, fetched, stale = await self._anilist(aid, problems)
        idmal = _int(m.get("idMal"))
        (kit, kit_failed), mal = await asyncio.gather(asyncio.to_thread(self.kitsu, aid, idmal, problems),
                                                      asyncio.to_thread(self.mal, idmal, problems))
        reg = self.images.register
        rel = relations(m, library)
        done = set()                         # "order" holds the same items as the story-order rail: register once
        for item in [*rel["order"], *rel["source"], *rel["recommendations"], *(rel["studio"] or {}).get("items", []),
                     *(i for g in rel["groups"] for i in g["items"])]:
            if id(item) not in done:
                done.add(id(item))
                item["poster"] = reg(item["poster"])
        people = staff((m.get("staff") or {}).get("edges"))
        cast = characters((m.get("characters") or {}).get("edges"))
        for p in people:
            p["image"] = reg(p["image"])
        for c in cast:
            c["image"] = reg(c["image"])
            for va in (c["japanese"], c["english"]):
                if va:
                    va["image"] = reg(va["image"])
        kslug = ((kit or {}).get("attributes") or {}).get("slug")
        mal_key = bool(self.md.keys.mal_client_id)
        ratings = {"anilist": anilist_rating(m, fetched, stale),
                   "mal": mal_rating(mal, idmal, mal_key, self._as_of("mal", str(idmal)) if mal else None,
                                     any(p["provider"] == "MyAnimeList" and p.get("stale") for p in problems)),
                   "kitsu": kitsu_rating(kit, kit_failed, None, any(p["provider"] == "Kitsu" and p.get("stale") for p in problems))}
        nxt = m.get("nextAiringEpisode") or {}
        failed = {p["provider"] for p in problems}

        def status(name, used, configured=True, note=None):
            if not configured:
                return {"name": name, "status": "not_configured", "note": note}
            if name in failed:
                return {"name": name, "status": "stale" if used else "error",
                        "note": next(p["error"] for p in problems if p["provider"] == name)}
            return {"name": name, "status": "ok" if used else "no_data", "note": note}
        cover = (m.get("coverImage") or {})
        return {
            "anilist": m.get("id"), "mal": idmal, "kitsu": ((kit or {}).get("id")) if kit else None,
            "titles": titles(m), "format": FORMATS.get(m.get("format") or ""), "format_code": m.get("format"),
            "status": STATUSES.get(m.get("status") or ""), "status_code": m.get("status"),
            "source": SOURCES.get(m.get("source") or ""), "country": m.get("countryOfOrigin"),
            "episodes": _int(m.get("episodes")), "duration_min": _int(m.get("duration")),
            "season": (m.get("season") or "").title() or None, "year": _int(m.get("seasonYear")),
            "start_date": _date(m.get("startDate")), "end_date": _date(m.get("endDate")),
            "next_episode": {"episode": nxt["episode"], "at": int(nxt["airingAt"]) * 1000}
            if _int(nxt.get("episode")) and _int(nxt.get("airingAt")) else None,
            "synopsis": {"text": synopsis(m.get("description")), "source": "AniList", "url": f"https://anilist.co/anime/{aid}"}
            if synopsis(m.get("description")) else None,
            "genres": [g for g in m.get("genres") or [] if isinstance(g, str)], "tags": tags(m),
            "poster": reg(cover.get("extraLarge") or cover.get("large")), "banner": reg(m.get("bannerImage")),
            "age_rating": age_rating(m, kit), "studios": studios(m), "staff": people, "characters": cast,
            "trailer": (lambda t: {**t, "thumbnail": reg(t["thumbnail"])} if t else None)(trailer(m.get("trailer"))),
            "links": links(m, kslug), "ratings": ratings, "relations": rel,
            "providers": [status("AniList", True), status("Kitsu", bool(kit)),
                          status("MyAnimeList", bool(mal), mal_key, "add a MAL API Client ID in config\\metadata.toml "
                                 "for MyAnimeList's score")],
            "problems": problems, "stale": stale, "fetched_at": fetched,
        }
