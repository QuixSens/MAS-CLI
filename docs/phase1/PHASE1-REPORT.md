# Phase 1 report: backend foundation, web shell, library pages, local playback

Date: 2026-10-21. Status: **complete; one open decision (Edge, below).**
Evidence: `docs\phase1\evidence\` (test summaries, screenshots, containment audit).

Final test run (2026-10-21 18:05, after the last code change): **unit 55 passed, integration 16 passed,
web 25 passed, 0 failed** (`evidence\test-summary.txt`).

## What was built

| Part | Files |
|---|---|
| Shared resume/launch logic (CLI behaviour unchanged) | `src\watchtracker\actions.py` (new: `resume_plan`), `launch.py` (`spawn_detached`, used by `watch play --detach` too), `cli.py` (`cmd_resume` acts on the plan) |
| Backend | `src\watchweb\`: `app.py` routes, `security.py` envelope, `localmedia.py`, `jobs.py`, `views.py`, `settings.py`, `server.py`, `launcher.py`; entry `src\watchweb_main.py` |
| Frontend | `web\` (React 19, TypeScript, Vite 7; custom design system in `web\src\styles.css`), built into `web\dist` |
| Launchers | `Start-Web.ps1/.cmd`, `Stop-Web.ps1/.cmd`; setup `scripts\Setup-Web.ps1` |
| Dependencies | `envs\web` (starlette 1.9.0, uvicorn 0.54.0, click, h11, anyio, idna, typing-extensions) and `envs\web-test` (httpx, httpcore, certifi, psutil), hash-pinned in `config\web-requirements.txt`, `config\web-test-requirements.txt`, installed with the project's Python (`--require-hashes --no-deps --only-binary`); npm packages in `web\node_modules` (`web\package-lock.json`) |
| Tests | `tests\unit\test_cli_resume.py`, `tests\web\` (security, API, real-mpv playback, real server process), `tests\containment\` (audit tools incorporated from Phase 0) |
| Docs | `docs\WEB.md`, README, ARCHITECTURE |

Pages: Home, Continue Watching, History (titles / sessions, filters), Statistics,
Watchlist, Local Media (library folders, file browser), title page (progress,
coverage strip, sessions, identity), Settings & diagnostics, Discover
placeholder behind the Anime / Movies & Series switch (honest "next phase"
state; no fabricated content). Now Playing (from `watch.db`) and toasts are
global; search is Ctrl+K or `/`.

Not changed: the tracker's schema (still v1), identities, spool format, Lua
script, ingestion, resume/viewing-time/coverage/completion/rewatch rules,
anime-sh and MovieBox-TUI.

## Acceptance criteria

| Criterion | Result | Evidence |
|---|---|---|
| All existing tests pass (40 unit + 16 integration reported earlier) | **Pass.** The suite now has 43 pre-existing unit tests (3 were added to `test_ingest.py` on 2026-10-20 23:57, after `TEST-RESULTS.md` was written); all pass, as do all 16 integration tests, before and after the changes | `evidence\test-summary.*`, `docs\phase0\evidence\phase1-baseline-summary.txt` |
| Project-local launcher, binds only to 127.0.0.1 | **Pass** | `test_web_server.py`: the process's only listening socket is 127.0.0.1; every LAN address refuses; second instance refused; start/status/stop |
| Pages use real project data | **Pass** | `test_web_api.py` compares every page to the library functions; screenshots of the real library in `evidence\screenshots\` |
| Local playback from the website identified and tracked through the bundled mpv | **Pass** | `test_web_playback.py` (real mpv): launcher `web`, title/year/kind from the file, same media record as direct mpv; audit window 3 (production launcher): session `web`/`eof`, watched |
| Resume within one second | **Pass** | `test_web_playback.py`: mpv's first position and the session's start are within 1 s of the recorded position; the start equals `watch resume`'s plan |
| Security tests (Host/Origin, sessions, invalid playback, arbitrary executables, unapproved paths) | **Pass** | `test_web_security.py`: 9 Host values, Origin/`X-WT`/content type/body size, token reuse and expiry, session expiry, launcher secret, 30+ malformed or hostile play requests, a planted `cmd.exe` media source, `.exe`/`.m3u` files, a junction out of the library, a removed folder, static traversal |
| Existing transactional APIs; no competing progress writer | **Pass** | Reads use query-only connections (a write attempt fails); every progress table is byte-identical after all read endpoints; the only writes are watchlist rows and manual completions through `library.watchlist_*` / `mark_watched` |
| Modified launch/resume logic keeps CLI behaviour, with regression tests | **Pass** | `test_cli_resume.py`: 10 tests written and passing on the unmodified code first (exact output and launch arguments for every route), still passing after; plus 2 for the shared plan and `--detach` |
| Fresh containment audit | **Pass for application data, with one browser finding (below)** | Section below |

## Containment audit (no admin: snapshots + control window + process sampler)

| Window | Application-owned writes outside the project | Standard tool / OS / browser writes |
|---|---|---|
| Idle control, 165 s | - | 3 files, 4 HKCU keys (other programs) |
| Fresh `Setup-Web.ps1 -WithTests` (pip, npm ci, build) | **none** | npm debug logs in `%LOCALAPPDATA%\npm-cache\_logs` (packages came from its cache) |
| Website session with Edge app window, local playback, normal window close | **none** | GPU driver caches, Windows window/jump-list bookkeeping, Windows account caches (Edge `identity_helper.exe`), Edge's `PreferenceMACs\WatchTracker` key - and **your own Edge profile (`Profile 5`) was opened by Edge when the window closed** |
| Server + local playback, no browser | **none** | GPU driver caches, Windows window bookkeeping |

The real `data\watch.db` and app stores were verified unchanged after the audit.

## Findings

1. **Edge opens your own Edge profile when its app window is closed normally.**
   Seen three times (two in Phase 0, one now), never with a forced kill. My
   Phase 0 attribution to `--inprivate` was wrong and is corrected in
   `docs\phase0\EDGE-REGISTRY-RESIDUE.md`. Your default browser is also Edge, so
   `-Browser default` uses that profile directly. Cause unconfirmed (hypothesis:
   Edge's background relaunch after the last window closes). **Decision needed.**
2. **An audit-script bug leaked one test event file into the real spool.**
   `WATCHTRACKER_DATA_DIR` isolates the tracker's Python side, but the mpv
   script only honours `WATCHTRACKER_SPOOL_DIR`. The file was found before any
   daemon ingested it and moved to `evidence\containment\leaked-spool-*.jsonl`;
   the real database has no trace of it (checked). The audit script now sets
   both. The same applies to `watch play` under `WATCHTRACKER_DATA_DIR` (tests
   only; existing behaviour, not changed).
3. **Job status after a quick exit:** a job reported "closed before playback
   started" when mpv exited before the ingester caught up. Fixed: a 5 s grace
   period before concluding.
4. **Tracker parser (existing behaviour, not changed):** a title starting with
   the word "Web" ("Web Series (2019).mkv") is filed as a provisional video
   (the word is read as a WEB release tag). "Webster (2001)" parses normally.
5. **The same film from two MovieBox providers** (MovieBox, 4KHDHub) is two
   records by design; the UI now labels the provider so they are distinguishable.
6. Rail cards, episode labels and watched-title positions were corrected after
   reviewing screenshots of the real library.

## Known limits of Phase 1

- Anime and MovieBox titles are listed and tracked but played from their apps
  (the page says where); Discover is a placeholder until Phases 2-3.
- No artwork yet (generated covers); identity corrections stay in the CLI.
- Watchlist entries link to library titles; adding from discovery needs the
  watchlist identity migration planned for Phase 2.
- Starlette warns that its test client will move to `httpx2`; tests pass on httpx 0.28.1.

## Decision needed before Phase 2

How should the website open in a browser, given finding 1?

- **A.** Keep the Edge app window (site data in `data\browser`); accept that
  closing it briefly opens your Edge profile, as if Edge were started.
- **B.** Let me run one diagnostic session to identify the relaunch and test
  Edge switches that may prevent it (each run touches `Profile 5` once more).
- **C.** Turn off Edge's "Startup boost" / background running in Edge settings
  yourself (an Edge setting, outside the project), then I re-audit.
- **D.** Use another browser you prefer, via `-Browser none` and the printed link.
