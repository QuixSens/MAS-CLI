# Phase 3 report: Movies & Series through the website

Date: 2026-10-21. Status: **complete. Open items are listed at the end.**
Evidence is in `docs\phase3\evidence\`: test summary, live results, containment diffs, the migration record and screenshots.

**Final test run** (2026-10-21 22:10, final code):

| Suite | Passed | Failed | Before Phase 3 |
|---|---|---|---|
| unit | 61 | 0 | 57 |
| integration | 16 | 0 | 16 |
| web | 50 | 0 | 34 |

The new tests are 4 migration tests and 16 offline MovieBox tests. Live provider tests ran separately and are reported in their own section below. They are not counted in the table.

## What changed

| Part | Change |
|---|---|
| `src\moviebox-bridge\` (new) | The production bridge. It is a small Rust binary that uses MovieBox-TUI's library (`apps\MovieBox-Tui`) as a dependency; nothing is copied. The protocol is JSON lines on stdio. Operations: `version`, `search`, `homepage`, `details`, `releases`, `captions` (subtitles), `play`, `shutdown`. Errors are structured (`bad_request`, `not_found`, `unavailable`, `timeout`, `provider`, `no_stream`, `unsupported`, `player`, `io`). Each provider call has its own timeout, and request lines are limited to 1 MiB. `play` re-fetches title details itself if a restart lost them. After mpv exits, the bridge stops the DASH sidecar and deletes the downloaded subtitle, as the TUI does. It answers `--proxy-for-vlc` itself, which MovieBox's DASH sidecar needs. Test-only operations, the IPC option and a fake catalog exist only with `MOVIEBOX_BRIDGE_TEST_OPS=1`. The Phase 0 spike is untouched. |
| `scripts\Build-MovieBoxBridge.ps1` (new) | Builds with the project's own toolchain in `tools\`, offline and `--locked`. The lockfile is MovieBox-TUI's own; the only difference is the bridge's version line, which I checked. |
| `scripts\Setup-Web.ps1` | Also builds the bridge when `tools\rust` exists. `-SkipBridge` turns this off. |
| `src\watchweb\moviebox.py` (new) | Supervises the bridge: calls with timeouts, crash recovery, a restart budget, stuck-bridge replacement, and safe shutdown. Also contains the Movies & Series service: opaque release and subtitle ids, re-resolved after a bridge restart; resume from the tracker; video jobs; and the library route, which picks MovieBox's last-played release, else the best release up to 1080p. |
| `src\watchweb\app.py`, `views.py`, `jobs.py`, `images.py` | New routes under `/api/v1/video/...`. `POST /api/v1/play {video: {release_id, caption_id?}}`. MovieBox and 4KHDHub library titles now play from the website. Jobs can watch an mpv started by someone else, by pid. Watchlist adds accept `{video: ...}` and `{anime: ...}`. The image allow-list adds MovieBox and TMDB image hosts. The launch `next` route now also accepts a title page. The lifespan shuts the bridge down. |
| `src\watchtracker\winproc.py` | Adds `ProcessWatch`, which watches a process by pid and holds its handle so the pid can't be reused. |
| `src\watchtracker\migrations\0002_watchlist_identity.sql`, `db.py`, `library.py` | Schema v2: watchlist entries can now hold a title's identity and metadata. Every migration of an existing database first makes an integrity-checked backup. `watchlist_add` accepts an identity and doesn't duplicate an entry; `watchlist_list` links an entry to its title once that title is played. |
| `web\` | Movies & Series Discover page (`#/discover`) and title page (`#/title?p=&s=`). Library search covers the MovieBox catalog in Movies mode. Watchlist rows for titles not yet watched. "Add to watchlist" on anime pages too. The stale "next phase" badge and placeholder are removed. |
| Not changed | Tracker ingestion and identities. The Lua script. The resume, viewing-time, coverage, completion and rewatch rules. MovieBox-TUI's source and anime-sh. CLI behaviour. |

## Requirements

| # | Requirement | Result | Evidence |
|---|---|---|---|
| 1 | Production bridge with supervision, timeouts, crash recovery, structured errors, safe shutdown | **Pass** | `BridgeSupervision` (5 tests). See "How the supervision behaves" below. |
| 2 | Discovery, search, details, seasons and episodes, release and source selection, subtitles, Play, Resume | **Pass** | `WebVideo` tests 1–4, the live test, and the screenshots |
| 3 | Keep MovieBox's provider engine and the bundled mpv | **Pass** | Every provider, resolver, subtitle, sidecar and player call is MovieBox-TUI's own code. mpv comes from `MOVIEBOX_MPV_PATH`, the bundled mpv. |
| 4 | Keep the canonical tracking engine and its rules | **Pass** | Sessions are recorded only by the mpv script and the ingester. Identities are `moviebox:<provider>:<subject>[:s<S>e<E>]`. One session per player. 0 ingest errors. |
| 5 | MovieBox and 4KHDHub playback, DASH sidecar and subtitle paths, the right title recorded | **Pass, except live DASH** | **Offline:** a real DASH stream went through MovieBox's sidecar, and the fake CDN saw no request from mpv itself. A subtitle was downloaded by MovieBox's code, loaded by mpv as an external track, and deleted after playback. **Live:** a MovieBox movie with an English subtitle, a MovieBox episode and a 4KHDHub movie were all recorded under the right identity. **Live DASH was not executed:** MovieBox served no DASH release today. |
| 6 | Resume passes the right position; MovieBox-TUI shows the same progress; no stale or duplicate history | **Pass** | **Offline:** mpv started within 1 s of the tracker's `resume_plan` position. MovieBox's startup history equals the tracker's position (±2 s, because MovieBox stores whole seconds). `import_history` imported 0 items and `imported_progress` stayed empty. **Live:** tracker 12.012 s, bridge start 12 s, mpv's first position 12.0 s; MovieBox history 16 s against the tracker's 16.016 s. |
| 7 | Website and MovieBox-TUI at the same time; tracker or bridge restarts during playback | **Pass** | The real `moviebox-tui.exe` ran (hidden console) while the website played; afterwards a restarted TUI applied its inbox and showed the progress. Bridge killed between listing and playing: the release was found again. Bridge killed during playback: mpv played on and the session is whole. Real tracker daemon force-killed during playback and restarted: it caught up from the spool, with one session and no gaps. Website restarted during playback: the bridge stopped with it, mpv kept playing, and the new website's Now Playing showed the session from `watch.db`. |
| 8 | Watchlist for titles that were never watched (migration with backup, tests, existing entries kept) | **Pass** | Migration `0002`; `test_watchlist_migration.py` (4 tests); `WebVideo` test 9. See "The real database" below. |
| 9 | CLI and anime keep working; the tracker keeps ownership of progress | **Pass** | All earlier unit, integration and web tests pass, including `test_cli_resume.py` and all Phase 2 anime tests. The website writes no progress. |
| 10 | Data stays in the project; no unnecessary Windows changes | **Pass** | See the containment audit below. |

### How the supervision behaves

- **Start:** the bridge starts on first use.
- **Timeouts:** every call has one. A timed-out call fails on its own; the bridge stays up and keeps answering.
- **Stuck bridge:** three timeouts in a row kill it, and the next call starts a new one.
- **Crash:** only the calls in flight fail, with `bridge_stopped` and the exit code. The next call starts a new bridge.
- **Restart budget:** at most 5 starts in 2 minutes. After that the bridge reports itself `bridge_unavailable` for a while.
- **Shutdown:** the website sends `shutdown`, closes the bridge's stdin, and kills it after 5 s.
- **Website gone:** the bridge exits by itself when its stdin closes.
- **Test operations** are refused unless `MOVIEBOX_BRIDGE_TEST_OPS=1` is set.

### The real database

`data\watch.db` was migrated deliberately with `evidence\migrate_real_db.py`; the record is `evidence\migrate-real-db.json`.

- The backup is `data\backups\pre-migration-v1-v2-20261021-213922.db`. It is schema v1, passes its integrity check, and every table is identical to the database before the migration.
- After the migration, no table's data changed apart from `schema_migrations`, and every new watchlist column is empty.

## Live provider tests (2026-10-21, internet)

These are separate from the mocked tests above. Results are in `tests\results\web-video-live.json`, also copied to the evidence folder.

| Step | Result | Details |
|---|---|---|
| MovieBox movie | **passed** | "Interstellar [Hindi]". 3 releases on `bcdn.hakunaymatata.com`. Subtitle "English" loaded in mpv. Session `moviebox:moviebox:5038022591622040232`, movie. Resume ±0.012 s. MovieBox-TUI history matches. 0 imported. |
| MovieBox episode | **passed** | Breaking Bad, Original Audio (MovieBox lists each dub as its own title). Session `…:6207982430134357800:s1e1`, episode, 8.0 s. |
| MovieBox DASH | **not executed** | MovieBox served no DASH release. The test checked 10 front-page movies; a wider probe checked about 90 titles (3 front pages plus 8 searches, movies and series). Every stream was a direct MP4 from `bcdn`; MovieBox's play-info endpoint returned no signed DASH stream. The DASH path is covered offline only, using MovieBox's real sidecar code. |
| 4KHDHub movie | **passed** | Dune (`/dune-movie-195/`). Six releases, 8.8–76 GB, hosted on `greenmotors.club`. The 8.8 GB 1080p HEVC release resolved and played. Session `moviebox:fourkhdhub:/dune-movie-195/`, movie, 8.0 s. |
| Artwork | **passed** | MovieBox poster (330 KB) and TMDB poster (67 KB) came through the image proxy. |
| Anime retest (Phase 2 items) | **not executed for the proxy part** | AniList is still disabled ("temporarily disabled due to severe stability issues"). hianime played, from cache. anikoto again failed before resolving a stream, so the real-CDN de-obfuscating proxy is still not exercised. Results: `web-anime-live-retest.json`. |

## Containment

I took filesystem and registry snapshots around the offline MovieBox tests plus the live test (160 s window), and an idle control window (106 s) for comparison. The diffs are `containment-diff-moviebox-tests.json` and `containment-diff-control.json`.

Nothing was written outside the project by the website, the bridge, MovieBox's DASH sidecar, mpv or MovieBox-TUI. Everything that did change outside it was one of these:

- your Brave profile;
- VS Code;
- Windows widgets;
- Office telemetry keys (these also changed in the idle control window);
- the NVIDIA and Intel driver shader caches (seen in earlier phases too);
- this session's own task output.

## Fixed during the phase

- **Replaying right after closing mpv** returned the previous, finished job, because the double-click guard looked at any active job. For video jobs the guard now only applies while a job is still opening.
- **Test fakes:**
  - ffmpeg's DASH muxer wrote its segments into the current folder, the project root. I deleted the 126 stray `.m4s` files from my test runs and now run ffmpeg inside its output folder.
  - The fake CDN didn't clamp byte ranges past the end of a file.

## Open items and known limits

1. **Stopping MovieBox or local players from the website is not offered.** You stop them by closing the mpv window. I recorded this for follow-up as you asked, and added no separate progress-management path to work around it.
2. **The live DASH path is not exercised**, because MovieBox isn't serving DASH right now. To retest, rerun `tests\live\test_web_video_live.py`; it looks for a DASH release on MovieBox's front page.
3. **AniList outage and anikoto failure** are unchanged from Phase 2. To retest the real-CDN proxy path, rerun `tests\live\test_web_anime_live.py`.
4. **MovieBox reports one placeholder size (824,720 bytes) for every release today.** The website hides sizes under 50 MB rather than showing "1 MB"; MovieBox-TUI would show the placeholder.
5. **History can't tell website plays from MovieBox-TUI plays.** Sessions started from the website are labelled launcher `moviebox`, exactly like MovieBox-TUI's, because the tracker's Lua script labels every MovieBox session that way.
6. **The same title playing in MovieBox-TUI and the website at once** would share MovieBox's single state file for that episode. That is MovieBox's own design; the tracker records two separate sessions correctly.
7. **The anime double-click guard has the same pattern** as the video bug fixed above. In practice its window is small, because anime jobs end as soon as mpv exits. It is Phase 2 code, so I left it unchanged and am recording it here.
8. **The MovieBox crash integration test is timing-sensitive under heavy load.** It failed once while I was running live probes at the same time (MovieBox's whole-second value was 9, against the tracker's 8.6), and passed 16/16 when rerun alone and in the final run.
9. **Edge:** when you close the app window normally, Edge briefly opens your own Edge profile. This is unchanged, as agreed.

## Manual tests to do

1. In the Edge app window, go Discover → a series → pick an episode → pick a release and a subtitle → Play. Close mpv after a while, then reopen the title and check that Resume starts there.
2. Play a 4KHDHub title in a visible mpv. Large releases can take several seconds to start.
3. Open MovieBox-TUI (`.\run-moviebox.ps1`) after watching something from the website; it should show the same progress. Also try having it open while the website plays.
4. Add a title you have never watched to the watchlist from its page, watch it, and check that the watchlist entry shows its progress.
5. Run `Stop-Web` while something is playing. mpv should keep playing, and after `Start-Web` the title should show in Now Playing.
