# The website (Phases 1-3)

A local website for the watch history: Home, Continue Watching, History,
Statistics, Watchlist, Local Media, title pages, Settings & diagnostics,
(Phase 2) **anime** through anime-sh's own services, and (Phase 3) **movies &
series** through MovieBox-TUI's own engine: discovery, search, details,
seasons and episodes, releases, subtitles, Play and Resume. It plays everything
in the bundled mpv.

## Android TV app (2026-11-08)

The same website runs standalone on the user's Android TV (backend on the TV, TV layout, native player): see [TV.md](TV.md). The desktop is unchanged; the TV layout only switches on inside the app (or with `?tv=1`).

## Movies & Series (Phase 3)

* **Where:** Movies mode in the sidebar switch, or `#/discover` (MovieBox's front
  page, Movies / Series filter, and search. **All sources** is the default:
  MovieBox, 4KHDHub, HDHub4u, MoviesDrive, Movies4u and DudeFilms at once,
  one card per film or show, listing the sources that have it. A provider that
  fails or times out is only missing from the result. One provider can also be
  searched alone. The four "hub" sites are 4KHDHub's family, strong on Hindi
  films and series; their first search loads a catalog index from the site's
  sitemaps, cached 12 h; their current domains come from phisher98's
  domains.json, refreshed at most every 12 h when the bridge or TUI starts and
  cached in `cache\moviebox\hub-domains.json`, with `MOVIEBOX_<SITE>_URL`
  still winning) and
  `#/title?p=<provider>&s=<id>` (title page: poster and facts, audio versions
  (MovieBox lists each dub as its own title), seasons and an episode grid with
  the tracker's watched / in-progress state, the release list for the selected
  movie or episode with quality, size, codec, host, DASH and subtitle markers.
  The season list also holds seasons and episodes only another copy has
  (`/api/v1/video/seasons`, each copy's details merged by number, cached 10 min;
  2026-12-03: MovieBox had Panchayat S1-4, HDHub4u S5 too). Releases come
  **from every source that has the title** (`/api/v1/video/copies`: the group
  of the search that listed it, still filling in while slow sources answer -
  the page asks again every second while `pending` names any; a title opened
  from History or Home is searched by its plain title, without "[Hindi]",
  season span or year, which the hub sites' indexes would not match). Each copy
  keeps its own identity, and a copy never played resumes where another
  source's copy of the same film or episode left off (through `works`),
  an external-subtitle picker, Resume / Start over, Add to watchlist). Library
  search (Ctrl+K) also searches MovieBox while in Movies mode. History, Continue
  Watching and title pages play MovieBox and 4KHDHub titles too (the release
  MovieBox last played for that episode, else the best one up to 1080p).
* **Best release across sources (2026-11-08):** every release is graded on the server (`grade_release`): theatre recordings (CAM / TS / TC / HDTC) and files named after another title (MovieBox's "The Night Manager" 2023 id serves "Zakhm" files) last, then resolution up to 1080p, how it was made (REMUX > BluRay > WEB-DL > WEBRip > HDTV; MovieBox's re-encodes count as small WEB copies), then size. The title page pre-selects the best release of all sources ("Best available", a Best chip; the viewer's pick or the file played last time win), sorts each source's list the same way and marks theatre copies, other-title files and releases that would not open ("Down just now", kept 30 min). When a release will not open, the next one of the same or higher resolution plays, from **any** source that has the title (the closest resolution first, then the best graded); lower quality, theatre copies and other-title files are never picked by themselves. Hub-site copies show the IMDb poster of the title they link.
* **Complete discovery (2026-11-28):** the bridge's `releases` op answers `{items, incomplete}`; `incomplete` (a reason, or null) says a hub site skipped a page or listed from an index still being refreshed. The website passes it on (`/api/v1/video/releases`), and accepts an older bridge's bare list. The title page asks a source whose list was partial, or that failed with a 5xx or network error, again after 2, 5 and 12 s, then says some releases may be missing (with Ask again). It never shows one episode's releases under another while the new list loads (`useApi(..., {exact: true})`), keeps the viewer's pick by source, file and quality when a source is listed again, and says "Still asking N sources" until every source has answered. Switching audio keeps the episode on screen. A narrower search no longer shrinks a title's known group of copies (title page and playback fallback). Every listing is logged: `timing provider=X op=releases ms=N result=ok|no_match|partial|<error> s<S>e<E> n=<count> [incomplete='...']`. MovieBox's "No stream sources available" (an empty placeholder listing) counts as no releases, not a failure.
* **Downloads (2026-11-06):** the title page's Download button saves the selected release to
  `downloads\video\<title>\` (`/api/v1/video/download`, `/downloads`, `/download/cancel`; `.json` sidecar per
  file, so finished downloads are listed after a restart). Play on a download opens it in mpv under the title's
  own identity (bridge op `play_file`): through `appending://` while it is still arriving (seek within what has
  arrived), as a plain file once complete. A dropped connection resumes with a byte range, or by reading past the
  saved bytes when a host ignores it. For big remuxes. Files on hosts that cannot seek are never listed or played.
* **Inspect (2026-11-06):** a release row's Inspect button reads the first 24 MB of the file with the bundled
  ffmpeg (`/api/v1/video/inspect?release=`) and shows its real video / audio / subtitle tracks: the sites' labels
  are often wrong (KMMovies' "WEB-DL H.265" Race 2 is an H.264 Blu-ray remux with DTS-HD MA).
* **What runs:** `build\moviebox-bridge\moviebox-bridge.exe`, built from
  `src\moviebox-bridge` against MovieBox-TUI's own library (`apps\MovieBox-Tui`,
  not copied): its providers and 4KHDHub resolver, subtitle download, DASH
  sidecar proxy, and the player command with MovieBox's own tracker options. The
  website talks to it over JSON lines on stdin/stdout (`src\watchweb\moviebox.py`).
  It runs with MovieBox-TUI's state (`data\apps\moviebox`), so both see the same
  caches and history.
* **Supervision:** started on first use; each call has a timeout; a crash fails
  only the calls in flight, and the next request starts a new bridge (at most 5
  starts in 2 minutes, then it reports itself unavailable for a while); three
  timeouts in a row replace a stuck bridge; on shutdown the website asks it to
  stop, closes its stdin and kills it after 5 s; it also exits by itself when
  the website's end of the pipe closes. Errors reach the page as structured codes
  (`timeout`, `unavailable`, `no_stream`, `bridge_stopped`, ...). Its log is
  `logs\moviebox-bridge.log` (stderr) plus MovieBox's own log in `logs\moviebox`.
  mpv is started detached and keeps playing through any of this.
* **Resume and tracking:** the start handed to mpv is the tracker's resume point
  for that exact identity (`moviebox:<provider>:<subject>[:s<S>e<E>]`, the same
  rule as `watch resume`); "Start over" starts at 0. The session is recorded by
  the mpv script and the ingester like every other play (launcher `moviebox`).
  MovieBox's own Lua tracker still writes MovieBox's playback inbox, so
  MovieBox-TUI shows the same progress the next time it starts (or when its own
  player next closes). Nothing is written to MovieBox's history by the website.
* **Stopping:** close the mpv window (see the limits in `docs\phase3\PHASE3-REPORT.md`).

## Watchlist (Phase 3)

Titles can be added from their Movies & Series or Anime page, also when they
were never played: the entry stores the identity the tracker will give the title
(schema v2, `watchlist.identity_key`) and the provider's title, year, kind and
artwork, taken by the server. Once the title is played, the entry shows its
progress. Adding the same title again returns the existing entry. Typed titles
and entries from before work as they did.

## Anime (Phase 2)

* **Where:** Anime mode in the sidebar switch, or `#/anime` (Discover: airing this
  week, trending, this season, search) and `#/anime/<AniList id>` (show page:
  episodes with the tracker's watched/in-progress state, Resume / Start over,
  Sub / Dub, a source picker listing every provider entry anime-sh found).
  Library search (Ctrl+K) also searches AniList while in Anime mode. History,
  Continue Watching and title pages play anime episodes too.
* **Catalogue (2026-10-25):** the show page also has community ratings (AniList with its
  score distribution, Kitsu, MyAnimeList with an optional Client ID; never combined),
  watch order, characters and voice cast, key staff and studios, trailer, where to watch,
  tags and relation rails, from `/api/v1/anime/<id>/info`. Anime films open this page,
  not the film page. See [ANIME.md](ANIME.md).
* **What comes from where:** the catalog (Discover: trending, this season, airing;
  show details and relations; covers) comes from **AniList directly**
  (`src\watchweb\anilist.py`, stdlib only): it works without anime-sh, shares one
  in-memory cache, batches cover lookups, serves a stored answer (up to 7 days) when
  AniList fails, and backs off for a minute after a 429 / 403 / 5xx (AniList has
  answered 403 "temporarily disabled" for days) while showing its own message.
  **anime-sh itself** (`src\watchweb\anime.py`, in the website's process) still
  does what only it can: forgiving search ranking (AniList's search is strict; direct
  search is the fallback), provider fan-out and the source picker, resolvers,
  liveness probe, de-obfuscating proxy and `PlaybackService.play_and_track` with
  intro/outro skip, stream fallback and auto-next. Playback needs anime-sh's own
  Anime model, which it fetches through its own cached AniList client - so
  `/api/v1/anime/status` reports `available` (playback) apart from `catalog`. Its
  state is the TUI's (`data\apps\anime-sh`): history, its own progress, caches. No
  provider logic is copied.
* **Resume:** before a play, canonical progress for *that one episode* is written
  into anime-sh's store (`adapters.anime_sh.sync_back(only=(id, episode))`; skipped
  while the anime-sh TUI runs - it now holds `data\run\anime-sh.lock`), and the
  start handed to mpv is the tracker's resume point for every episode played,
  including auto-next. "Start over" starts at 0:00 and writes nothing back.
* **Sub / dub (2026-10-29):** the language a show resumes in is the one it was last
  *played* in, from anime-sh's own record of which provider entry played it
  (`provider_map`, written on the first played frame by any app), else anime-sh's
  `playback.audio`, else sub (`AnimeService.preferred_audio`). Continue Watching / the
  library's `{"media": ...}` play, the show page's default (`/api/v1/anime/<id>` →
  `audio: {preferred, why}`; an explicit `?audio=sub|dub` in the URL wins) and
  `watch resume` (adds `--dub`) all use it. Before this, every resume from the
  library was hard-coded to sub. A dub that no source has is reported as such
  ("...dubbed yet - switch to sub"); it never silently plays the sub. Subtitles
  are not a preference, but since 2026-11-01 they depend on the audio (anime-sh's
  `domain/subtitles.py`): on a dub, only a signs-and-songs track starts showing,
  otherwise none does. The English tracks stay loaded, and `j` in mpv cycles them.
  On a sub, English dialogue starts showing. AniZone carries dubs as audio tracks in
  one playlist, selected with `--alang`; HiAnime's are separate files.
* **Source list (2026-11-01):** `/api/v1/anime/<id>/sources` returns `items` and `providers`, each provider's
  outcome (`ok`, `no_match`, `filtered`, `timeout`, `blocked`, `error`, `crashed`), shown under the list. An
  entry whose title doesn't confirm the season stays selectable, marked "season not confirmed". Auto-play
  never uses one that names another season.
* **Dub language (2026-11-01):** when AniZone is a source, the page offers its dub languages. The choice is
  per show (`anime.audio_lang.<id>` in `kv`) and applies only when AniZone plays that show.
* **Up next (2026-11-01):** Home lists shows whose newest finished episode is under 45 days old and whose next
  episode hasn't been started. Anime plays from the card, and other shows open their page.
* **Opening and failing (2026-11-01):** a job counts as `playing` only once the tracker records real playback,
  and says so if mpv stays open for 30 s with nothing playing. A failed play lists each source's outcome on the page.
* **Movie fallback (2026-11-01):** a release that won't open moves to the next one of the same or better
  resolution, up to 4 files. It never drops quality by itself, and says how many lower-quality releases remain.
* **Movie search (2026-11-01):** search across sources answers within 5 s with what is ready, names the rest in
  `pending`, and the page asks again. Results are cached for 5 minutes, or 30 s if a source failed. A source
  that fails 3 searches running is skipped for 5 minutes. Every source stays in place.
* **Jobs:** every Play is a job with structured events (resolving, anime-sh's
  status lines, launching - with whether the stream proxy is used - playing,
  seeks, next episode, done / failed). Up to three at once; Now Playing shows
  them and can stop website-started anime players (mpv `quit`, so anime-sh saves
  normally).
* **When AniList is down:** discover sections and details fall back to the stored
  answer, then (if installed) to anime-sh's own cache, and show AniList's error per
  section otherwise. Shows anime-sh has cached (watched or opened before) still
  open and play - the same fallback anime-sh's own `play anilist:<id>` uses.
* **Artwork:** covers and banners through `/api/v1/img/<token>` (the page's CSP
  allows no other origin): only URLs the server took from AniList metadata,
  https on AniList's image hosts, images under 6 MB, no redirects; cached in
  `cache\web\img`.
* **Artwork for library rows:** every item carries `show` (`id`, `title`, `anime`,
  `video`), `artwork` and `backdrop`. The show key (`anilist:<id>`,
  `moviebox:<provider>:<subject>`, never an episode's) maps to poster/banner URLs in
  `cache\web\artwork.json`, filled whenever AniList / MovieBox metadata passes by.
  A show not in the index gets a lazy `/api/v1/art/<show media id>` (`?v=banner`)
  that resolves it on first view: AniList (batched), then anime-sh's library copy,
  or the MovieBox bridge's details. Failures are remembered briefly (10 min when the
  source errored, 24 h when it answered without art). Images are sent with
  `Cache-Control: private, max-age=604800`; everything else under `/api` stays
  `no-store`.
* **Image sizes and cache (2026-10-23):** items also carry `thumb`. Where the CDN
  offers renditions the server asks for one: TMDB widths (`/t/p/w185/...`) and
  MovieBox's Aliyun OSS resize (`?x-oss-process=image/resize,w_342`) - thumbnails
  185 px, posters 342 px, wide slots 780 px (a History thumbnail went from up to
  4 MB to ~15 KB). AniList URLs are used as they are. One upstream request per
  image at a time, one retry on a dropped connection / 5xx, definitive failures
  remembered for an hour. `cache\web\img` is capped at 200 MB (least recently used
  files go first; checked at start and every 40 downloads). A show with no
  artwork of its own uses another source's copy of it (see below). The page's
  `Art` component keys its state by URL (a cover already in the browser cache
  used to stay invisible after navigation), retries twice (1.5 s, 5 s) and shows
  portrait posters in wide slots over a blurred fill.
* **One title across sources (2026-10-23):** the same film or show from MovieBox
  and 4KHDHub - or two MovieBox dubs - is one *work* (`src\watchtracker\works.py`,
  rules in its docstring: same kind, normalised title, agreeing years, no
  contradicting durations; 4KHDHub's series year is its last air year). Nothing
  is merged in the database: each record keeps its provider identity, sessions
  and resume point. Lists show the work once - its most recently watched copy -
  with the others in `copies` and `group` as the list key. History adds up the
  copies' viewing time, sessions and completions; Continue Watching drops a film
  or episode finished later on another source; title pages show progress from
  the other source (`elsewhere`), and Play resumes from the newest copy, also on
  a source never played before. Search, statistics and the watchlist (adding a
  second source's copy returns the existing entry) follow the same rule.
* **Remove from history (2026-10-24):** the bin on a History row (and on a title's
  page) asks for confirmation, then `POST /api/v1/media/<id>/remove` (`{"show":
  true}` for every episode of a show) deletes the viewing records of the film or
  episode - of every source's copy of it - exactly like `watch history remove`
  (`watchtracker.forget`): a verified backup in `data\backups` first; sessions,
  segments, events, completions, imported app progress and derived progress in
  ONE transaction (a failure changes nothing and is reported); then the owning
  app's own history (anime-sh's database; MovieBox's `history.json` while
  MovieBox-TUI is closed, and its pending inbox state always). A removal mark
  per record (`kv history.removed.<id>`) makes the app imports ignore anything
  the app observed before the removal, so a copy MovieBox kept cannot bring the
  title back; viewing afterwards is tracked normally. Media and identity records,
  watchlist entries and artwork stay. A title that is playing is refused (409).
* **Home (2026-10-23):** a featured hero (the newest title in progress), then
  rails - Continue Watching, On MovieBox now (MovieBox's own front page, cached
  10 min server-side, minus what you watched), Recently Watched (without what
  Continue Watching already shows), Watchlist - and this week's numbers last.
  Rails list one entry per work (a show: its latest episode); History stays per
  episode.

## Use

```powershell
.\scripts\Setup-Web.ps1 -WithTests   # once: envs\web (+ envs\web-test), web\dist, build\moviebox-bridge
.\Start-Web.ps1                      # opens it (starts the local server if needed)
.\Start-Web.ps1 -Browser default     # in your default browser instead of an Edge app window
.\Start-Web.ps1 -Browser none        # only print the one-time sign-in link
.\Stop-Web.ps1                       # stop the server; anime it plays closes, progress saved; other players stay open and tracked
```

`.cmd` twins exist for both. The server listens on `http://127.0.0.1:47615/`
(another free loopback port if that one is taken) and exits by itself after 30
minutes without an open page or anything playing.

Requirements: the project's own Python and mpv (from `Setup-WatchTracker.ps1`).
Building the frontend needs Node.js/npm installed on the machine (any current
version; used only by `Setup-Web.ps1`, never at runtime). Microsoft Edge is used
for the app window when present.

## What it does - and does not - do

* **Reads** everything through the tracker's library functions
  (`watchtracker.library`), on query-only SQLite connections. Every number
  shown - resume position, viewing time, coverage, completions, rewatches - is the
  tracker's own.
* **Writes** only two things, both through the tracker's library functions in
  their own transactions: watchlist entries, and manual *watched* marks
  (a completion row with source `user`, removable). It never writes positions,
  sessions or progress: the mpv observer and the ingester remain the only progress
  writers.
* **Plays** a file by starting the bundled mpv exactly like `watch play --detach`
  (`watchtracker.launch.spawn_detached`), labelled `watchtracker-source=web`.
  "Resume" uses the same decision as `watch resume` (`watchtracker.actions.resume_plan`).
  The tracker then records the session like any other: identity from the file
  (content fingerprint, path, then parsed name), positions about once a second.
* **Now playing** is read from `watch.db`, so it shows playback from any player
  and survives a restart of the website.

## Security model

| Threat | Control |
|---|---|
| Other machines on the network | The listening socket is created on `127.0.0.1` only (IPv4 loopback, `SO_EXCLUSIVEADDRUSE`); there is no host setting. No firewall rule is ever needed or created |
| Web pages you visit (CSRF) | State-changing requests need `Origin` = this site, the header `X-WT: 1` (forces a CORS preflight that is never answered) and a JSON body; the session cookie is `SameSite=Strict` |
| DNS rebinding | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` on every request, including the HTML |
| Other local programs / users | `/api` needs a session cookie (`HttpOnly`). Sessions come only from a single-use, two-minute launch token that the launcher fetches with the per-run launcher secret in `data\run\web.json` |
| Running arbitrary programs | Requests never carry paths, URLs or player options. Play targets are a media id (resolved by the tracker) or a file id from a library scan (an HMAC with a per-process key). At play time the file must still be a regular file with a video extension (no playlists), inside a library folder after resolving links, or a file the tracker already recorded for that title. mpv is started with a fixed executable path, an argument list (no shell) and `--` before the file |
| Escaping a library folder | Folders must be absolute paths on a lettered local drive; UNC and device paths are refused. Scans do not follow symlinks or junctions; play-time checks use the resolved path |
| Script injection | `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'…`; the build has no inline scripts or styles |
| Anime play requests | Only an AniList id (integer), an episode (finite, positive), `sub`/`dub` and an opaque source id the server issued for that show; stream URLs never come from the page. anime-sh resolves and starts mpv itself, as in its TUI |
| Artwork proxy as an open proxy (SSRF) | Serves only tokens for URLs it registered from metadata; host allow-list (AniList, MovieBox's `aoneroom.com` image hosts, `image.tmdb.org`), https only, no redirects, image types only, size cap |
| Movies & Series requests | A provider (`moviebox`, `fourkhdhub`, `hdhub4u`, `moviesdrive`, `movies4u`, `dudefilms`, or `all` for search only) and a title id checked against that provider's format (MovieBox: digits; the others: a relative site path without `..`, scheme or host); season and episode numbers; opaque release and subtitle ids the server issued. Stream and subtitle URLs never reach the page and are never accepted from it. The bridge's test operations exist only with `MOVIEBOX_BRIDGE_TEST_OPS=1`, which the website never sets |
| Watchlist metadata | Adding a found title takes only the provider id from the page; title, year, kind and artwork come from the provider through the server |

## Where things live

| | |
|---|---|
| `src\watchweb\` | backend: `app.py` (routes), `security.py`, `localmedia.py`, `jobs.py`, `views.py`, `settings.py`, `server.py`, `launcher.py`; Phase 2: `anime.py` (anime-sh in-process), `images.py` (artwork proxy) |
| `src\watchtracker\actions.py` | resume decision shared with the CLI |
| `web\` | frontend source (React + TypeScript + Vite); `web\dist` is the build the server serves |
| `envs\web`, `envs\web-test` | Python packages, hash-pinned in `config\web-requirements.txt` / `web-test-requirements.txt` |
| `data\web\settings.json` | library folders |
| `data\run\web.json`, `web.lock` | running server: port, pid, launcher secret |
| `data\browser\` | the Edge app window's own profile (opened InPrivate) |
| `data\apps\anime-sh\` | anime-sh's state, shared by the website and the TUI; `data\run\anime-sh.lock` exists while the TUI runs |
| `src\moviebox-bridge\`, `build\moviebox-bridge\` | the MovieBox bridge's source (Cargo crate depending on `apps\MovieBox-Tui`) and its build (`scripts\Build-MovieBoxBridge.ps1`; target dir `build\moviebox-bridge-target`) |
| `src\watchweb\moviebox.py` | bridge supervision and the Movies & Series service |
| `data\apps\moviebox\` | MovieBox-TUI's state, shared by the website's bridge and the TUI (history, playback inbox, config) |
| `cache\moviebox\` | MovieBox's caches, including downloaded subtitles (`subs`, deleted after playback) |
| `logs\moviebox-bridge.log`, `logs\moviebox\` | the bridge's stderr; MovieBox's own log |
| `data\backups\pre-migration-v1-v2-*.db` | the database as it was before the schema v2 migration |
| `cache\web\img\` | artwork cache |
| `logs\web.log` | server log |
| `tmp\web`, `tmp\browser` | the server's and Edge's temporary files |

## Tests

`.\Test-WatchTracker.ps1 -Only web` (also part of the default run):

* `tests\web\test_web_security.py` - Host/Origin/X-WT/content type/body size,
  sessions and launch tokens, launcher secret, static-file traversal, headers;
  every malformed or hostile play request (paths, URLs, options, executables,
  playlists, junction escapes, removed folders) refused without starting anything.
* `tests\web\test_web_api.py` - every page's data equals the library functions'
  output; reads leave every table unchanged; the only writes are watchlist and
  manual marks; read connections refuse writes.
* `tests\web\test_web_playback.py` - real bundled mpv: play from the library,
  resume within 1 s with the same start as `watch resume`, start over, and the
  same file played directly in mpv is the same title.
* `tests\web\test_web_server.py` - the real server process: listens on
  127.0.0.1 only, one instance, start/status/stop.
* `tests\unit\test_cli_resume.py` - pins `watch resume` / `watch play` output and
  launch arguments (written before the shared resume logic was extracted).
* `tests\web\test_web_anime.py` (Phase 2) - anime-sh's real pipeline against local
  obfuscated HLS episodes (`tests\web\anime_fakes.py`: fake AniList, provider and
  resolver only): discovery/search/details/sources/episodes, the proxy (mpv only
  talks to it; it turns PNG-disguised segments into MPEG-TS), intro skip, auto-next,
  scoped write-back and resume, start over, stop, the library route, two jobs at
  once, no duplicate sessions; plus request validation, the not-installed path and
  the artwork allow-list.
* `tests\unit\test_anime_scoped_sync.py` - `sync_back(only=...)` writes one episode
  and stands back while anime-sh runs; the CLI's unscoped call is unchanged.
* `tests\live\test_web_anime_live.py` (internet, opt-in) - real providers through
  the website; results in `tests\results\web-anime-live.json`.
* `tests\web\test_web_video.py` (Phase 3) - the real bridge and mpv against a
  local CDN (`tests\web\video_fakes.py`: only the provider's answers are fake):
  bridge supervision (timeouts, stuck bridge, crashes, restart budget, shutdown,
  exit when the website disappears, test operations off by default); catalog,
  title, releases and subtitles through the API without stream URLs; a DASH movie
  through MovieBox's sidecar; Resume within 1 s of the tracker; MovieBox-TUI's own
  history afterwards; no duplicates on import; an episode with a downloaded
  subtitle; the library route; bridge restarted between listing and playing and
  killed during playback; the tracker daemon killed and restarted during
  playback; the website restarted during playback; the watchlist; and the real
  MovieBox-TUI running at the same time.
* `tests\unit\test_watchlist_migration.py` (Phase 3) - the v2 migration: backup
  first, existing rows unchanged, failed backup stops it, identity entries.
* `tests\live\test_web_video_live.py` (internet, opt-in) - MovieBox movie (with
  subtitle and resume), MovieBox episode, a DASH release if MovieBox serves one,
  4KHDHub, artwork; results in `tests\results\web-video-live.json`, with
  `not_executed` for a provider that does not answer.

`tests\web\screenshots.py <dir> [pages]` takes headless-Edge screenshots through
the real sign-in flow.

## Containment

Measured in the Phase 1 audit (`docs\phase1\PHASE1-REPORT.md`): application data,
dependencies, configuration, caches and logs stay inside the project. Writes
outside it come from standard tools and the system: npm's shared cache
(`%LOCALAPPDATA%\npm-cache`, when building), GPU driver shader caches, Windows
window bookkeeping, and Edge.

**Edge, read this:** in the Edge app window the site's own data stays in
`data\browser`, but Edge writes its preference key
`HKCU\Software\Microsoft\Edge\PreferenceMACs\WatchTracker`, its sign-in helper
touches Windows account caches, and **closing the window normally makes Edge
briefly open your own default Edge profile** (observed three times; cause not yet
confirmed - see `docs\phase0\EDGE-REGISTRY-RESIDUE.md`). If Edge is your default
browser, `-Browser default` opens the site in that profile directly.

## Film pages (2026-10-25)

`#/work/<id>`: one page per film across local files, MovieBox and 4KHDHub, with status, playback per
source, metadata, ratings and the Custom Weighted Score. Endpoints `/api/v1/works/<id>`, `/metadata`,
`/completed`, `/split`; `/api/v1/media/<id>/note`; `/api/v1/frame/<id>`, `/api/v1/local/thumb/<file>`,
`/api/v1/local/register`; `/api/v1/history?status=completed`. Optional keys: `config\metadata.toml`.
Discover's title pages open the same film page: `work_id` in `/api/v1/video/title`, else
`POST /api/v1/video/register`. Letterboxd's ratings come from its official embed (CSP `frame-src
https://embed.letterboxd.com` only). See [FILMS.md](FILMS.md).
