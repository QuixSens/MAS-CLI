# Phase 2 report: anime through the website

Date: 2026-10-21. Status: **complete; unresolved items listed at the end.**
Evidence: `docs\phase2\evidence\` (test summary, live-test result, screenshots,
containment diff).

Final test run (2026-10-21 20:51, final code): **unit 57 passed, integration 16 passed, web 34 passed,
0 failed**; live anime test passed separately (opt-in suite).

## What changed

| Part | Change |
|---|---|
| `src\watchweb\anime.py` (new) | anime-sh's own `Container` in the website process; jobs as asyncio tasks with events routed per job (concurrent plays); the bundled mpv by path, observed; scoped write-back before a play; tracker resume handed to mpv for every episode (incl. auto-next); start over; stop; opaque source ids; AniList-outage fallback to anime-sh's cached show |
| `src\watchweb\images.py` (new) | artwork proxy (registered AniList URLs only, host allow-list, https, no redirects, images ≤ 6 MB, disk cache `cache\web\img`) |
| `src\watchweb\app.py`, `jobs.py`, `views.py`, `server.py` | anime routes (`/api/v1/anime/...`, `/api/v1/img/...`, `POST /api/v1/jobs/<id>/stop`); `POST /api/v1/play` takes `{anime: {anilist, episode, audio, source}}` and sends library anime titles to anime-sh; jobs gained `resolving`, events and the current episode; lifespan closes anime-sh cleanly (waits for its jobs) |
| `src\watchweb\launcher.py` | Edge InPrivate app window on the project profile (`--inprivate`), as requested |
| `src\watchtracker\adapters\anime_sh.py` | `sync_back(..., only=(anilist, episode))` (website only; skipped while the TUI runs); `launch()` holds `data\run\anime-sh.lock` while anime-sh runs. Unscoped `sync_back` and everything the CLI calls behave as before |
| `web\` | Anime Discover (`#/anime`), show page (`#/anime/<id>`) with episode grid, sub/dub, source picker, Resume / Start over; AniList results in library search (Anime mode); Now Playing shows opening jobs and a Stop button; real covers; anime titles in History / Continue Watching play from the website |
| Not changed | tracker schema (v1), identities, spool, Lua script, ingestion, resume / viewing-time / coverage / completion / rewatch rules; anime-sh's source and its install in `envs\anime-sh`; MovieBox-TUI |

## Requirements

| Requirement | Result | Evidence |
|---|---|---|
| anime-sh's existing Python services | **Pass** | `anime.py` uses `build_container()`, `SearchService`, `AniListMetadata`, `ProviderManager`, `PlaybackService`; nothing copied |
| Tracker, database, Lua script, tracking preserved | **Pass** | schema v1 unchanged; all pre-existing unit / integration tests pass; sessions are recorded by the mpv script and ingester only |
| Discovery, search, details, episode selection, source selection, Play, Resume | **Pass** | `test_web_anime.py` tests 1-4; live test; screenshots |
| De-obfuscating proxy | **Pass (offline); not reached live** | Offline: every launch used the proxy; the fake CDN was only ever contacted by it; a PNG-disguised segment came out of the proxy as MPEG-TS (`0x47` sync at 0 and 188). Live: the one provider whose CDN needs it (anikoto) returned "no source worked" before resolving, so the real-world proxy path was not exercised today |
| Intro skipping | **Pass** | offline: seek 0:02 → 0:06, anime-sh's "Skipped intro", coverage excludes the 4 s; live: "Skipped intro" on hianime/ZokoAnime |
| Automatic next episode | **Pass** | episode 1 played to EOF → episode 2 launched by anime-sh in the same job → both sessions completed; a stop does not roll on |
| Scoped resume write-back | **Pass** | only the played episode is written (the other episode's stale row untouched); anime-sh then computed the same start (it read the written row); mpv's session started within 1 s of the tracker's position; start over writes nothing; `test_anime_scoped_sync.py` incl. the TUI-lock case |
| Consecutive sessions | **Pass** | 1 → 2 (auto-next), start-over rewatch, resume: one session each, identities `anilist:<id>:e<n>` |
| Concurrent jobs, no duplicate sessions | **Pass** | two shows at once: two jobs, two players, events routed to the right job, exactly two new sessions; every player instance has exactly one session; `ingest_error` 0; importing anime-sh's own store afterwards imports nothing |
| CLI behaviour preserved | **Pass** | `test_cli_resume.py` (12) and all CLI integration tests pass |
| Application-owned data in the project | **Pass** | snapshot diff around the anime tests (offline + live): no writes outside the project from the website, anime-sh, its proxy or mpv; only the user's own running Vivaldi and one Windows audio key changed |
| Browser launch (basic check) | **Pass** | `Start-Web` → one Edge window, `--inprivate --profile-directory=WatchTracker`, titled "Home · Watch Tracker - [InPrivate]"; normal close; server stop |

## Live test (2026-10-21 ~20:35, internet)

`tests\results\web-anime-live.json` (copied to evidence):

* **AniList API outage:** `403` - "The AniList API has been temporarily disabled due
  to severe stability issues." Search and the Trending / Airing lists show this
  message; anime-sh's cached season list and cached shows still work.
* Frieren (cached in anime-sh, as for a show watched before): sources hianime and
  anikoto; 28 episodes listed in 0.85 s.
* Best source: hianime (ZokoAnime host, not obfuscated) playing after 8.1 s, intro
  skipped, session `anilist:154587:e1`, launcher `anime-sh`, stopped by the website.
* Pinned to anikoto: anime-sh's own error after 2.6 s ("no source worked ...");
  no stream resolved, so no proxy use.

## Unresolved / known limits

1. **The real de-obfuscating proxy was not exercised against a live CDN** (the only
   provider that needs it failed upstream today). The proxy itself is anime-sh's
   code and passed the offline test; re-run `tests\live\test_web_anime_live.py`
   when anikoto works again.
2. **AniList outage at test time:** discovery and search that need AniList fail with
   its message; only cached shows open. Not a website fault, but it limits what
   could be verified live today (live search, trending, airing, covers of uncached shows).
3. **Edge:** InPrivate as requested; per the Phase 0/1 findings, closing the window
   normally still makes Edge briefly open your own Edge profile. Not investigated
   further, as agreed.
4. **Watchlist from discovery:** adding a show that is not in the library yet
   needs the watchlist identity migration; not done in Phase 2 (no schema change).
5. Stopping a *local-file* player from the website is not offered (close the mpv
   window); stopping anime players is.
6. Live provider availability varies; anime-sh's own error messages are passed
   through unchanged.
