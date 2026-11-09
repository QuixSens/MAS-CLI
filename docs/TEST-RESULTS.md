# Test results

## Latest run: 2026-11-01

`Test-WatchTracker.ps1 -AnimeSh`, on the working tree (raw output: `tests\results\summary.json`):

| Suite | Result |
|---|---|
| Tracker unit tests | **93 passed** |
| Tracker integration tests, real bundled mpv | **16 passed** |
| Website tests, real bridge and headless mpv | **152 passed** |
| anime-sh's own suite | **1092 passed, 2 failed, 5 skipped**. The 2 are the `test_download_integrity` tests that need `ffprobe`, which is not bundled |

**Known intermittent test failure:** `test_web_anime` `test_5` and `test_6` failed together in 2 of about 25 repeat runs, when one test mpv recorded a failed session and then a second one. The cause isn't established. The real `watch.db` had no such case when checked on 2026-11-01.

## Rebuild from scratch: 2026-10-20

Run on a tree rebuilt from scratch by `Setup-WatchTracker.ps1` (8.5 min, all doctor checks passing). Raw output: `tests\results\summary.json`, `summary.txt`, `performance.json`, `integration-measurements.json`, and `logs\test-*.log`.

| Suite | Result |
|---|---|
| Tracker unit tests (`tests\unit`, 40) | **40 passed** |
| Tracker integration tests with the real bundled mpv, anime-sh's playback path, MovieBox's launch/history code, and the CLI (`tests\integration`, 16) | **16 passed** |
| Performance measurements with the real background daemon (`tests\perf`, 4) | **4 passed** |
| Live network tests (`tests\live`, 2; opt-in) | **2 passed** |
| anime-sh's own suite, patched source + bundled mpv (1015) | **1012 passed, 3 failed, 5 skipped**. Pristine upstream in the same environment: 1000 passed, the **same 3 failed**, 5 skipped. The extra 12 are the new integration, season-filter, sub/dub and history-removal tests |
| anime-sh's own live mpv test (`ANIME_SH_LIVE=1`, real public HLS stream, bundled mpv) | **passed** |
| MovieBox-TUI's own suite, patched (single-threaded) | lib: **404 passed, 3 failed** (399 + 4 stream-recovery + 1 resolution test); all 132 integration tests **passed**. Pristine upstream: 399 passed, same 3 failed |

**The pre-existing failures, identical with and without our patches:**
- anime-sh `test_it_still_stops_at_the_last_aired_episode`: the fixture hard-codes a next airing date of 2026-10-05, which is now in the past.
- anime-sh `test_download_integrity` (2 tests): need `ffprobe`, which the bundled ffmpeg package does not include. `anime download` itself uses ffmpeg, which is present.
- MovieBox: 3 Android/Termux-emulation tests that do not run on Windows. In cargo's default parallel mode, both trees additionally show 0–2 varying failures caused by tests that share process-wide environment variables (three runs of each tree recorded; see MODIFICATIONS.md).

## Acceptance criteria

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Local movie via `.\watch.ps1 play` | **Pass** | `test_01` (exact wrapper command line); CLI test; live test runs `watch play` end to end |
| 2 | Local movie via `.\vendor\mpv\mpv.exe` directly | **Pass** | `test_01`: same media record as #1, launcher `direct` vs `cli`, both completed, second flagged rewatch |
| 3 | Anime episode through anime-sh | **Pass** | Live: `watch launch anime play frieren -e 1` → real provider stream → recorded as `anilist:154587:e1` "Frieren: Beyond Journey's End". Offline: anime-sh's real `PlaybackService`/`MpvPlayer` with a local stream (`test_anime_sh`) |
| 4 | Movie through MovieBox-TUI | **Pass (local stream)** | MovieBox's own `player::command()` + history code via the probe; one canonical session, `moviebox:moviebox:9001`, title from MovieBox. Streaming from MovieBox's providers needs the interactive TUI → manual step below |
| 5 | TV episode through MovieBox-TUI | **Pass (local stream)** | Probe with season 1 episode 2 → `Test Show S01E02`; manual step below for a real provider |
| 6 | Online stream from the terminal | **Pass** | Live: public HLS stream via `watch play`; offline: local HTTP stream carrying a token (`test_09`) |
| 7 | Missing or ambiguous metadata | **Pass** | `test_10` (unidentifiable file → provisional → corrected, session kept); unit tests for same name / different duration → separate records + `pending` |
| 8 | Pause excluded from viewing time | **Pass** | `test_02`: 5 s pause; viewing 8.9 s over 14.0 s wall |
| 9 | Seeks not counted as watched | **Pass** | `test_03`: coverage exactly 0–5, 10–15, 40–45 s; 15–40 not counted |
| 10 | Speed changes | **Pass** | `test_04`: 1×/2×/0.5× → viewing 9.9 s, content 15.1 s, coverage = content |
| 11 | Resume to the nearest second | **Pass** | `test_05`: saved 21.3 s, reopened at 21.3 s |
| 12 | Stop at 30/89/90/100 % | **Pass** | `test_06`: 30 % and 89.1 % not completed; 90.5 % completed (threshold); EOF completed (eof) |
| 13 | Natural EOF completes | **Pass** | `test_01`, `test_06`, unicode file in `test_08` |
| 14 | Rewatch kept separately | **Pass** | `test_01`, unit `test_rewatch_kept_separately` (completion_count 2, second session `is_rewatch`) |
| 15 | Abrupt termination → last durable checkpoint | **Pass** | `test_07` and 5 kills in `perf`: loss ≤ 0.8 s; end time = last checkpoint; no invented viewing |
| 16 | Multiple concurrent players | **Pass** | `test_08`: 3 mpv processes (one at 2×, one with a Unicode path in a folder with spaces) plus a concurrent ingester; distinct instances, pids, sessions and positions |
| 17 | anime-sh navigation/playback controls still work | **Pass** | anime-sh suite: 1005 passed, including 40+ TUI tests (`tests/tui`), playback robustness, auto-next and skip tests; same failures as upstream |
| 18 | MovieBox playback, history, favourites, resume still work | **Pass** | MovieBox suite identical to upstream (`favorites_lifecycle`, `history_audit`, `player_contract`, `tui_acceptance` …); probe confirms its own tracker still updates its history |
| 19 | One session recorded once despite two observers | **Pass** | anime-sh: anime-sh's own progress row + tracker → 1 session, import skipped as the same observation; MovieBox: its Lua tracker + ours → 1 session; duplicate spool lines re-fed twice → 0 applied |
| 20 | Canonical progress reflected back into the apps | **Pass** | anime-sh: read back through anime-sh's own `SqliteLibrary.get_progress` (`test_canonical_progress_reaches_anime_sh_resume`); MovieBox: after a hard kill, MovieBox's own startup reconcile shows the canonical position (`test_episode_crash…`) |
| 21 | Episode identity not dependent on the stream URL | **Pass** | Unit: two different URLs, same anime-sh identity → same record; live: app streams stored by host only |
| 22 | Runs without a globally installed mpv | **Pass** | No mpv on PATH (`which mpv` empty before setup); all tests use `vendor\mpv` |
| 23 | No files written outside the folder | **Pass** | `watch audit check` since the start of the work (03:13) and since the pre-reset baseline: nothing attributable. Changed profile files belong to VS Code and the Claude Code harness. No `%LOCALAPPDATA%\{anime-sh,moviebox-tui,mpv}`, `~\.cargo`, `~\.rustup`; `%APPDATA%\mpv` untouched |
| 24 | No PATH/profile/registry/association/service/task changes | **Pass** | Audit compares HKCU/HKLM PATH, Run/RunOnce, `.mkv/.mp4/.avi/.webm/.m3u8` associations and UserChoice, scheduled tasks, services, PowerShell profile hashes: unchanged |
| 25 | Downloads, caches, build outputs inside the folder | **Pass** | `tmp\downloads`, `cache\pip`, `tools\cargo-home`, `build\moviebox-target`, `cache\fontconfig`; doctor's location check |
| 26 | Works offline for local files | **Pass** | All local-file integration tests use generated media and a loopback HTTP server only |
| 27 | Backup, restore, JSON/CSV export, recovery | **Pass** | Unit `test_backup_restore_replay_export` (restore + spool replay brings back post-backup viewing; corrupt backup refused); CLI test runs backup → restore → export |
| 28 | Removal = delete the folder | **Pass (by construction + audit)** | No registrations of any kind exist (#24). Not executed destructively |

## Measurements (normal playback, real daemon, this machine)

| Metric | Result |
|---|---|
| Checkpoint interval during playback | mean 0.991 s, p95 1.000 s, max 1.013 s (122 checkpoints / 120 s) |
| Position sample → durable (fsync'd) commit, steady state | p50 174 ms, p95 283 ms, max 300 ms (other runs: max 365 ms) |
| Same, first checkpoint of a player | ≤ ~1.03 s (clock anchoring + idle poll) |
| Commit duration incl. fsync | p50 4–9 ms, p95 ≈ 11–12 ms (varies between runs) |
| Position lost on `taskkill /F` of mpv | 0.0 / 0.4 / 0.8 / 0.2 / 0.5 s (max 0.8 s) |
| Duplicate events | 18 re-fed events → 0 applied, 18 skipped, no new rows |
| Contention: 3 players + a CLI writing every 250 ms | 0 errors, 0 busy retries, mean latency 200–233 ms per session |
| Tracker CPU / memory | 0.58 % of one core over 2 min; 26–27 MB working set |
| Database growth, 2-hour session | ≈110 KB per hour (one updated session row); spool ≈1 MB per hour (archived, 90-day retention) |

## Manual steps (need a person at the interactive TUI)

MovieBox-TUI with a real provider stream (#4, #5 with live sources):
```powershell
.\Start-WatchTracker.ps1 -NoMenu
.\run-moviebox.ps1          # search a film, play it ~1 min, quit mpv; then a series episode
.\watch.ps1 history --sessions -n 5
```
Expected: sessions with source `moviebox`, the MovieBox title, and for the episode `S..E..`. After a restart of MovieBox, its Continue Watching shows the same position as `watch resume`.

anime-sh TUI navigation (#17, interactive):
```powershell
.\run-anime.ps1             # search, open a show, play an episode, use auto-next/skip, quit
.\watch.ps1 status          # while playing: title "… E<n>", position advancing every second
```

## Follow-up fixes (2026-10-20, after first use)

| Report | Cause | Fix | Verified |
|---|---|---|---|
| *Cyberpunk: Edgerunners 2* "no source worked" | AniList: **Not Yet Released** (Fall 2026); no provider has episodes | none needed | Season 1 resolves a stream on this machine |
| *Classroom of the Elite 4th Season* not playing although released | anime-sh's season filter kept an unrelated "Shield Hero Season 4" (similarity 0.56) and dropped "Classroom of the Elite IV" (0.96) | Season filter applies to strong title matches only (see MODIFICATIONS.md) | Sources now list "Classroom of the Elite IV" (16 eps) on hianime + anikoto; episode 1 resolves a stream; new regression tests pass |
| MovieBox: every title "No stream sources available" | MovieBox API serves a deprecation clip to this client since ~2026-10-14 (upstream outage) | Upstream PR #208 applied, with `isVip=false` | The Odyssey and Backrooms: 1080p MP4s; The Night Manager S1E1/S1E2: 480p MP4s. Each confirmed by fetching the file header (`ftyp`) |
| Firewall prompts cancelled | Prompts came from a MovieBox *test* program listening during the test suite; no rules affect anime-sh, MovieBox or mpv | none needed | Firewall rules listed |
| anime: only subs | Dub is a setting (`playback.audio`, default sub) | TUI key `a` switches sub/dub and saves it | Dub sources resolve (Frieren, Classroom of the Elite IV); TUI tests pass |
| Remove an anime from the watch history | No way to do it in the TUI | TUI `x` x2 on Continue watching; `watch history remove <ID>`; anime-sh removals carried over to the tracker (mass disappearance ignored) | TUI, unit and CLI tests pass |
| MovieBox: no 4K, some titles 480p only | Episodes were listed at the lowest resolution only; 4KHDHub labelled every release 2160p | Request every advertised resolution; fix 4KHDHub quality detection | The Night Manager S1E1/E2 now 1080p first (469/465 MB); Dune: Part Two on 4KHDHub: real 2160p REMUX/DV first, 1080p correctly labelled |
