# Anime pages (2026-10-25)

`#/anime/<AniList id>` is the anime page. It has two halves:

- **Hero, episodes and playback.** `GET /api/v1/anime/<id>` (`anime.py`):
  AniList directly, with anime-sh as the fallback.
- **The catalogue.** `GET /api/v1/anime/<id>/info` (`animeinfo.py`):
  identity, community ratings, credits, relations, links. It is slower,
  cached, and a failure never affects playback.

Discover, search results, History, Continue Watching, the watchlist and related
cards all open this page by AniList id. Nothing has to be played or registered
first.

## Identity

- **The canonical id is the AniList id.** It is already how the tracker keys
  anime: anime-sh records are `anilist:<id>` (episodes `anilist:<id>:e<n>`),
  and `works` never title-matches them.
- **Streaming sources are not identities.** anime-sh's sources (its providers)
  are playback routes under that one id, so they never create anime records of
  their own.
- **Other catalogues are reached only through ids.**
  - MyAnimeList: the `idMal` AniList publishes.
  - Kitsu: Kitsu's own mapping of the AniList id (`/mappings?filter[externalSite]=anilist/anime`),
    else of the MAL id.
  - A mapping that returns more than one Kitsu entry is treated as no match.
  - Titles are never searched, so remakes, sequels and similar titles cannot be
    confused.
- **Anime films open the anime page.** An anime-sh film is stored as a `movie`
  row (category anime), and it has a work like every show-level record.
  - It used to get a `work_id` in lists, so History opened the *film* page.
    That page identifies films on Wikidata by title.
  - Since this change, items whose show is an AniList record carry no `work_id`
    (`views.item`), and `itemHref` opens `#/anime/<id>`.
- **Search hits say where they open.** Header search hits carry `anime` and
  `work_id`, so a hit opens its anime or film page instead of the technical
  media page.

## Sources (researched 2026-10-25)

| Source | Access | Used for | Not used / why |
|---|---|---|---|
| **AniList** GraphQL | No key. Terms: free for non-commercial use; no hoarding, no use as storage; not inside *competing tracker services*. Rate limit 90/min, temporarily 30/min ("degraded"); 429 with `Retry-After` | Titles (romaji / English / native / synonyms), format, status, source, dates, season, episodes, duration, synopsis, genres, tags, studios, key staff, characters with Japanese and English voice actors, relations, recommendations, the main studio's other works, trailer, official and streaming links, artwork. Its own score, score distribution, rankings, popularity and favourites | — |
| **Kitsu** JSON:API (`kitsu.app/api/edge`) | No key | Kitsu's average rating, rating rank, popularity rank and member count. The **age rating** and its guide (AniList has only an adult flag) | Synopsis, artwork (AniList's are better) |
| **MyAnimeList** API v2 | Free Client ID (`config\metadata.toml` `[mal] client_id`). The API License and Developer Agreement allows MAL content **only directly through the API**, non-commercial use as granted, attribution allowed ("authorized by MyAnimeList") | MAL's mean score, rank, popularity rank, member and scoring-user counts | **Jikan** and other unofficial MAL mirrors work by scraping MAL, which the agreement rules out; Jikan also did not answer from this network |
| Anime News Network encyclopedia | Public XML API | — | Its staff and production data duplicates AniList's, with an extra format to maintain |
| Official sites, licensed streaming services | Linked as AniList lists them | "Official site" and "Where to watch" links (https only, disabled links dropped) | No availability API |

**No rating embeds exist.** Neither MAL nor AniList offers an official score
widget or embed (searched 2026-10-25), so nothing is framed. The page draws each
rating from its API with a link to the source.

**About AniList's tracker clause.** AniList's terms forbid using its API in
"competing, non-complementary services", including list and tracker services.

- This is a single-user program on one PC. It is not offered as a service, and
  it already depended on AniList through anime-sh.
- It keeps no copy of AniList beyond the pages its user opens (bounded cache,
  below).
- If this program were ever offered to other people, this clause would need
  AniList's permission (contact@anilist.co).

## Ratings policy

- **AniList is the primary community rating**, the anime equivalent of
  Letterboxd. The card shows:
  - the weighted score (out of 100) and the number of ratings, which is the sum
    of the score distribution
  - the score distribution itself, drawn as a chart
  - all-time and seasonal rankings ("#300 highest rated all time" and similar)
  - members (popularity) and favourites
- **MyAnimeList** (needs a Client ID) shows its mean score out of 10, its rank,
  its popularity rank, "scored by N" and member counts.
- **Kitsu** shows its average out of 100, its rank, its popularity rank and its
  member count.
- **Ranks, popularity, members and ratings are kept apart** and labelled.
- **A missing score is "Unavailable"** with the reason and a link. It is never
  0, and a missing score never hides counts that do exist.
- **There is no combined score.**
  - The three scales differ: AniList's is a weighted 100-point score, MAL's a
    10-point mean, Kitsu's a 100-point mean of 20-step ratings.
  - The communities differ in size by up to 100×. In live samples, AniList had
    75k–610k ratings where Kitsu had a few thousand members.
  - Their rating habits differ too.
  - A blend would hide this and add no information beyond the three numbers, so
    the page says the scores are not combined.

## Relations

AniList's relation types are grouped. Each anime appears once, in the first
group that has it, and the page's own anime never appears:

| Rail | Relation types |
|---|---|
| Watch order (strip) and "Story order" | `PREQUEL`, `SEQUEL`. Prequels first, then sequels, each in release order |
| Side stories & spin-offs | `PARENT` ("Main story"), `SIDE_STORY`, `SPIN_OFF` |
| Alternative versions | `ALTERNATIVE` (remakes, retellings, film versions) |
| Recaps & compilations | `SUMMARY`, `COMPILATION`, `CONTAINS` |
| Other related | `CHARACTER`, `OTHER`, anime `SOURCE` / `ADAPTATION` |
| Source material | Manga and novel entries of any relation. These open on AniList, because the site has no manga pages |
| Recommended by AniList users | `recommendations` with at least one vote, anime only, minus everything above |
| More from *studio* | The main **animation** studio's most popular works (its id must be among the main studios), minus everything above |

Only direct prequels and sequels are shown. Walking a whole franchise would take
one request per hop.

## Pipeline

- **AniList: one GraphQL request per page.**
  - About 40 KB, about 1 s, complexity accepted.
  - It goes through the existing client (`AniList.info`), which provides
    in-memory caching (6 h), request coalescing, at most three requests at a
    time, and backoff on 429 / 403 / 5xx.
- **AniList answers are also kept on disk.** They are stored in
  `cache\web\meta\metadata.db` (`anilist-info:<id>`), so the page still shows,
  marked stale, after a restart while AniList is down. The limit is 7 days, the
  same as the client's.
- **Kitsu and MAL go through `MetadataService`.**
  - Disk cache: Kitsu 3 days, MAL 1 day.
  - A failed request is not retried for 15 minutes.
  - Per-host backoff, at most three requests at a time.
- **A failed provider becomes a note.** The page shows a note in its Sources
  list, with the last good value marked stale where there is one.
- **All artwork goes through the site's image proxy** (`images.register`).
  - Hosts: AniList's CDN and YouTube stills.
  - Files are cached and size-bounded. Cards whose artwork is missing get title
    cards, and people without a photo get initials.
- **AniList data quirks handled.**
  - Aliased fields with different arguments return the same data. Asking for
    Japanese and English voice actors as two aliased `voiceActors(language:)`
    fields gave English twice. The page asks for voice actors once and splits
    them by `languageV2`.
  - Trailer ids can arrive with trailing whitespace. They are cleaned and
    validated (`[\w-]{6,20}`, YouTube only).
  - Descriptions contain spoiler blocks (`~!…!~`), which are removed. Spoiler
    tags are hidden and only counted.

## Security

- **No new frames or scripts**, and the CSP is unchanged.
- External links: catalogue links are built from ids, so they cannot be
  tampered with. AniList's streaming and official links must be plain https,
  with no credentials, no whitespace and no quotes.
- All text is rendered as text.
- Ids from the page are integers checked by the router. Kitsu slugs are
  checked against a pattern.

## Limits

- **MyAnimeList's score needs a Client ID.** Without one the MAL card says so
  and links to the MAL page.
- **MovieBox / 4KHDHub anime are not linked to AniList.** A MovieBox series
  that is an anime stays a Movies & Series title. Linking it would need a title
  match, which the identity rules forbid.
- **Records keyed `mal:<id>` have no anime page.** These are anime-sh records
  without an AniList id, which is rare.
- **People and studios link to nothing.** The site has no pages for them, so
  character, staff and studio names are plain text.
- **No full franchise chain.** Watch order shows direct prequels and sequels
  only.
