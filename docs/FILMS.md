# Films across sources, watch status, film pages (2026-10-25)

## Canonical films ("works", schema v3)

The tracker keys what it plays by source: `local:<title>:y<year>` for a file,
`moviebox:<provider>:<subject>` for MovieBox / 4KHDHub, `anilist:<id>` for
anime-sh. Before v3 the same film from a file, MovieBox and 4KHDHub was three
unrelated media rows. Only MovieBox and 4KHDHub rows were grouped, and only at
read time (`works.py`). Local files were never grouped, which is why duplicate
cards appeared.

Since v3 (`src\watchtracker\migrations\0003_works.sql`):

- `work` holds one row per film or show: title, year, IMDb / TMDb / Wikidata
  ids, how it was linked (`single`, `title`, `external-id`, `user`) and
  `locked` (a person decided).
- `media.work_id` links every show-level record to its work.

Source records are unchanged. Each keeps its own sessions, resume point and
playback reference, so nothing recorded is moved or rewritten to link them.

### Linking rules (`watchtracker.works`)

1. **Same IMDb id.** Identifying a film on Wikidata or TMDb sets its IMDb id
   (website, below). Two works with the same IMDb id are merged into the older
   one, unless a person locked either. The old id then redirects
   (`works.moved_to`).
2. **Title rules.** These are the earlier `works.py` rules, now also covering
   local files. A record joins a work only if its title matches, its year
   agrees, and no member of the work contradicts it on year or duration.
   - Year agreement: same year; ±1 year only with a compatible duration; a
     missing year only with a compatible duration.
   - Compatible duration: within 5 % or 90 s.
   - A local file named without a year is parsed as a "video". At 40 min or
     longer it takes part as a possible film, which needs a fitting duration.
3. **Otherwise** the record is a work of its own.

So remakes such as Vikram Vedha 2017 and 2022 stay apart, and a film never
joins a series. If a record fits two works, it joins neither and is flagged
(`pending_reconciliation` kind `ambiguous-work`). Anime records are always
their own works.

Linking is idempotent and runs in these places:

- the ingest transaction
- both app-history imports
- `open_db`: all records right after the v3 migration, otherwise only unlinked
  ones

The one automatic move is a single-record work that is unconfirmed (no id, not
locked) joining a work that fits it, for example once MovieBox reports the
title. Works with several members are never split automatically.

Corrections:

- `watch works split <media>` takes a record out into a locked work.
- `watch works link <media> <work>` puts a record into a work.
- The website's "Not the same film?" button does the same as `split`.

**Migration.** v2 to v3 is additive (a new table, a new nullable column). It
runs after the integrity-checked `pre-migration-v2-v3-*.db` backup and
changes no recorded data. Tested: a v2 database with duplicates is grouped
correctly and every session, progress, completion, source, external id,
watchlist row and note is byte-identical.

## Watch status

- **Mark completed** (`library.mark_work`, `POST /api/v1/works/<id>/completed`,
  `watch works complete <id>`) records one manual completion on the copy
  watched most recently, and only if the film is not already completed.
  Repeated clicks change nothing. `mark_watched` for episodes is idempotent the
  same way.
- `progress.recompute` now treats a manual completion newer than any playback
  as the newest state. Before this change a manual mark never cleared
  "in progress", because `latest_completed` came only from sessions.
  - The real last position is kept.
  - Watching again later starts a rewatch.
  - `rebuild_all` keeps marks on titles with no sessions.
- A manually completed film leaves Continue Watching under either resume
  policy. History has a "Completed" filter (`?status=completed`).
  "Mark not completed" removes only manual marks; tracked completions are real
  viewings and stay.
- **Across sources** (`library.work_progress`), the newest state of any copy
  wins. A completion is "completed", a resumable position is "in progress".
  Ties go to the completion, then to the oldest record.
- **Resume across sources.** Playing a local copy starts at the newest resume
  point of any copy whose length fits. Playing MovieBox already did this for
  its siblings, which now include local files. Copies of a different cut keep
  their own position.

## Film pages (`#/work/<id>`)

`GET /api/v1/works/<id>` comes from the database only and is fast: status,
every source with its own progress and play button, notes, sessions and
completions. `GET /api/v1/works/<id>/metadata` is separate and cached, so a
failing provider never blocks the page or playback.

| Data | Source | Key |
|---|---|---|
| Identity (IMDb / TMDb / Letterboxd / RT ids), director, cast, genres, countries, languages, companies, dates, runtime, related films | Wikidata (CC0), via the API and search index | none |
| Synopsis (when there is no TMDb overview), poster | Wikipedia article (CC BY-SA) | none |
| Posters of related films found on Wikidata | Those films' Wikipedia articles: one batched `pageimages` request, cached for 30 days | none |
| Cast photos | Wikimedia Commons (free files only) | none |
| IMDb rating + votes | IMDb non-commercial dataset `title.ratings.tsv.gz` (personal use; refreshed at most every 2 days into `cache\web\imdb`) | none |
| Letterboxd rating distribution + weighted average | Letterboxd's official ratings embed (below) | none |
| Tomatometer / audience score | OMDb (current Tomatometer) with a key. Otherwise values recorded on Wikidata, shown with their date; one with no date or older than a year is marked "may be out of date" | optional |
| Overview, backdrops, cast photos with characters, trailers, review excerpts, the director's other films (with posters), similar films, collections, TMDB user score | TMDb | `config\metadata.toml` |
| Fallback when unidentified | The MovieBox / 4KHDHub page (description, genres, director, IMDb rating as listed) | none |

Limits:

- **Letterboxd and Rotten Tomatoes have no public API and are not scraped.**
  - Letterboxd's rating is shown through its documented embed
    (https://letterboxd.com/about/embed-our-ratings/). It is an iframe with
    the film's title, ratings chart and weighted average.
    - The URL is `https://embed.letterboxd.com/<ref>/embed-histogram/?theme=dark`.
      `<ref>` is `tmdb/<id>` (preferred), `imdb/<tt id>` or `film/<slug>`
      (`metadata.letterboxd_embed`).
    - The viewer's browser loads it. The server never fetches or reads it.
    - As the guide requires, the page keeps Letterboxd's title, a 150 px
      height and its background.
    - The iframe is sandboxed. The CSP allows only
      `frame-src https://embed.letterboxd.com`.
    - It loads only near the viewport. Offline, the page says so instead.
    - If it has not loaded after 15 s, a fallback line replaces it.
    - A link to the film on Letterboxd is always shown.
    - Cloudflare challenges headless browsers on that host, so automated
      screenshots show the embed blank. A normal Edge window shows the chart
      (verified 2026-10-25).
  - The Rotten Tomatoes audience score is never substituted for the
    Tomatometer. TMDB's user score has its own card and is never substituted
    for either.
- **Identification is strict.** The title must match, plus the year (or ±1
  year with a fitting runtime). Without a year, the runtime must fit and only
  one candidate may remain. Two fitting candidates count as "ambiguous": no
  pick, retried after 7 days. Errors are retried after 1 hour.
- **Wikidata's SPARQL service is not used.** It rate-limits by query cost.

**Custom Weighted Score.**

- Weights are set in `src\watchweb\ratings.py` (`WEIGHTS`, 50/30/20).
- Each rating is normalized to a 0–10 scale.
- Missing sources are left out and the remaining weights are scaled up to
  100 %. A missing rating is never counted as zero.
- At least two ratings are needed (`MIN_SOURCES`). A single rating would only
  be that rating rescaled, presented as if it were a blend.
- Letterboxd's embed cannot be read by the page, so Letterboxd normally shows
  as "not counted". In practice the score blends IMDb and the Tomatometer.
- The score is labeled approximate. The Tomatometer is a share of positive
  reviews, not an average rating.

**Related films ("More by …", series, similar).**

Before this change the Wikidata rails had no posters at all. `wd_related`
returned only id, title and year, so every card was a title card. Now:

- With a TMDb key, the director rail comes from TMDb
  (`/person/<id>/movie_credits`) and has posters.
- Without a key:
  - The English Wikipedia article of each Wikidata film comes back in the same
    `wbgetentities` request.
  - The posters come from one batched `pageimages` request (`wiki_thumbs`).
  - "No image" is cached as well. A failure is noted and not retried for 15
    minutes.
  - A film with no poster keeps its title card.
- Directors with the same films (a directing duo) share one rail.
- Wikimedia throttles bursts with 429, and a film page asks for many images at
  once. So images from upload.wikimedia.org are fetched with a descriptive
  User-Agent, at most two at a time, with one retry after a 429.

**TMDB attribution.** When TMDb data is on the page (`tmdb_used`), the Sources
footer shows TMDB's approved logo and the notice "This product uses the TMDB
API but is not endorsed or certified by TMDB", as TMDB's API FAQ requires. The
logo is `web\public\tmdb-logo.svg`, unmodified, from
themoviedb.org/about/logos-attribution, and smaller than the app's own marks.

**Artwork.** For a local film the poster comes from, in order:

1. another source's copy of the same film
2. the film's own metadata poster (remembered as `imdb:<id>`)
3. a frame from the file, labeled "Frame" in the page

Frames are made by `src\watchweb\thumbs.py`:

- ffmpeg's `thumbnail` filter about 20 % into the file, 480 px JPEG
- cached in `cache\web\frames` by path, size and mtime; the source is only read
- an undecodable file is remembered for a day
- at most two ffmpeg processes at a time

Local Media's "Details" registers a never-played file through the same
identity rules (`POST /api/v1/local/register`, idempotent).

### Opening a film from Discover

**The problem.** History, Continue Watching, Home and search link straight to
`#/work/<id>`, because their items carry the record's `work_id`. A Discover
result opens the provider's title page instead (`#/title?p=<provider>&s=<subject>`),
which knows only the provider's id. Its "Film page" link went to `#/media/<id>`,
and only once the title had been played. So a film found through Discover never
reached its film page.

**Now:**

- `GET /api/v1/video/title` returns `work_id` for a film that already has a
  provider record. It is null for series and for titles never seen.
- Otherwise "Film page →" calls `POST /api/v1/video/register {provider, subject}`,
  which returns `{media_id, work_id, created}`.
  - It creates the provider's record exactly as playing would
    (`identity.resolve_moviebox`), using the title, year and runtime the
    provider lists, then runs `works.sync`.
  - The usual linking rules decide the work: IMDb id, then title, year and
    duration.
  - An ambiguous fit stays a work of its own and is flagged.
  - The call is idempotent. A series answers 409 `not_a_film`.
- The provider's copy becomes one of the film's sources, with its own playback
  reference. The canonical work id is never used as a playback reference.
- The new record has no viewing, so it is not listed in History or Continue
  Watching.

## Known limits

- Series have works (linked across sources), but film pages, identification
  and "mark completed as a whole" are for films only.
- Local episode records are not matched to MovieBox episode keys on the
  MovieBox title page.
- Grouping uses title, year and duration. A local file whose name has neither
  the right title nor a year can only be grouped by a person
  (`watch works link`), or by IMDb id once both works are identified.
- At phone width (about 420 px) the app shell clips on the right on every
  page; this predates this change. Film pages stack into one column below
  900 px.
