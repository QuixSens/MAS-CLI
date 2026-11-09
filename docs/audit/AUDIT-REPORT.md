# Audit, cleanup and Android TV verification — 2026-11-10

Scope: desktop + Android TV audit, fixes, cleanup, regression, mobile preparation. **Mobile implementation has not been started.**
Companions: [PROJECT-MAP.md](../../PROJECT-MAP.md) (repository overview), [MOBILE-PLAN.md](MOBILE-PLAN.md) (mobile plan), `evidence/` (screenshots, logcat, JSON results), `tests/tv/` (the real-device audit driver).
Conventions: **PASS** = executed and passed; **FAIL** = executed and failed; **NOT RUN** = not executed; **LIMITED** = could not be verified for the stated reason.

## 1. Original state (audit)

**Size: ≈ 22.4 GB** in 16 top-level folders, **not a Git repository** (no history, no checkpoint), no `.gitignore`.

| Folder | Size | What it is | Verdict |
|---|---|---|---|
| `build/` | 10.1 GB | Cargo target dirs for MovieBox (desktop TUI, test probe, desktop bridge, Android bridge) + APK | final binaries are tiny (10 MB); 9+ GB were debug/test intermediates |
| `tools/` | 7.1 GB | Portable toolchains: Android (JDK21, SDK, **NDK 2.4 GB**, Gradle caches 1.4 GB), Rust, llvm-mingw, cargo-home, Python 3.11 | needed to rebuild; kept |
| `tmp/` | 2.1 GB | `downloads` 0.9 GB (toolchain archives), `tests` 0.9 GB (pytest dirs), old evidence workdirs | `tests` regenerable; `downloads` kept (see below) |
| `spikes/` | 1.1 GB | Phase-0 experiments: venv, Rust target, state | scripts are history; the rest regenerable |
| `data/` | 0.7 GB | **User data**: `watch.db` (93 titles, 117 sessions, 63 completions), backups, 633 MB Edge profile, release keystore | untouched |
| `android/` | 0.3 GB | Gradle project (5 MB source + 309 MB `app/build`) | kept |
| `vendor/` 0.3 GB, `cache/` 0.27 GB, `envs/` 0.11 GB, `web/` 65 MB (node_modules), `apps/` 43 MB, `tests/` 28 MB, `docs/` 27 MB, `src/` 2 MB | | all purposeful | kept |

Sensitive assets found: `data\android\wt-release.jks` + `keystore.properties` (release signing identity), `tools\android\user-home\debug.keystore`, upstream test keys inside `cargo-home` (harmless). None is tracked by the new Git repo.
Nested Git repos: `apps/anime-sh`, `apps/MovieBox-Tui` (pinned upstream commits; our changes are in `patches/`).
No duplicated source and no abandoned implementation found in `src/`, `web/`, `android/` (the only "old" material is Phase-0..3 evidence in `docs/`, kept as history). Large size was entirely build output, test scratch and toolchains.

### Architecture
Already well factored: one Python core (`watchtracker` 7.2 k lines, `watchweb` 8.4 k lines) + one React app (5.8 k lines) are shared by Windows (mpv + Edge) and Android TV (Chaquopy-embedded Python + WebView + Media3). Platform differences are confined to player and window. Weak points for a third platform:
1. Android Kotlin is a single module whose `PlayerActivity` (1,215 lines) mixes the Media3 engine with TV-remote UI.
2. "tv" is baked into shared names (`watchweb/tvplayer.py`, `watchtracker/tvtracker.py`, package `com.watchtracker.tv`).
3. ABI is armeabi-v7a only (the BRAVIA).
Recommended structure: **keep the current top-level layout** (a rename/monorepo reshuffle would break build scripts for no gain); add `PROJECT-MAP.md`; when mobile starts, split `android/` into `:core-android` + `:tv` + `:mobile` (see MOBILE-PLAN). No directories were moved in this pass.

## 2. Updated architecture / repository state
* Git repository initialised (`main`), 522 tracked files, 35 MB; baseline commit "Checkpoint before audit/cleanup" precedes every change. `.gitignore` excludes toolchains, build output, `data/`, nested repos, generated `jniLibs`.
* New: `PROJECT-MAP.md`, `docs/audit/*`, `tests/tv/*` (device driver, range server). README links both.
* Platform separation and shared modules are documented in PROJECT-MAP §1, §6.

## 3. Cleanup report
Approved scope (your choice: "safe set"). **Freed ≈ 8.5 GB** (list in `evidence/cleanup-removed.txt`):

| Removed | MB |
|---|---|
| `build\moviebox-target\debug` | 2,919 |
| `build\moviebox-test\debug` + `release` (probe exe + dll kept at `build\moviebox-test\`) | 3,632 |
| `tmp\tests\*` pytest scratch | 882 |
| `spikes\phase0\moviebox-bridge\target`, `.venv`, `bin`, `state` | 1,059 |

Retained on purpose: all final binaries (`build\moviebox\moviebox-tui.exe`, `moviebox-bridge.exe`, `watchtracker_probe.exe`, APK), `data\*` (DB, backups, Edge profile, keystore), all toolchains, `tmp\downloads` (0.9 GB; it holds the aarch64/x86_64 Rust std needed for mobile), release cargo targets (3.4 GB; deleting them makes the next MovieBox/bridge build a full recompile — available if you want more space), `tmp\tvtest` (TV test media). Remaining ≈ 13.9 GB, of which 7.1 GB are toolchains.
Not changed: documentation layout (phase reports remain as history), root entry scripts.

## 4. Android TV test report (real device)
Device: Sony BRAVIA 4K VH22, Android 12 (API 31), armeabi-v7a only, 3 GB RAM (~0.5 GB free), 3840×2160 (UI 1920×1080 @ 320 dpi), Wi-Fi 5 GHz −31 dBm, 14 GB free storage. App 0.1.0 **debug** build (the release APK was *not* rebuilt; debug↔release swap would wipe TV history). Permissions: INTERNET, ACCESS_NETWORK_STATE, WAKE_LOCK only. App data 58 MB files + 21 MB cache.

Executed with `tests/tv/tv_device_audit.py` (ADB key events + WebView DevTools). Final post-cleanup results:

| Area | Result |
|---|---|
| Cold start ×5 | first frame 1.04–1.14 s; content usable 2.8–3.4 s (backend ready ≈ 2.6 s from process start). PASS |
| Warm start | 93–135 ms. PASS |
| Navigation: top-bar walk over 9 screens by D-pad, Back with focus restoration (same card, same scroll), exit dialog (default "Stay") | PASS |
| D-pad fuzz: 48 random arrow presses on each of 9 screens (432 total) | focus never lost, no crash, no log errors. PASS |
| Search across 7 sources (`dune` 3.3 s, `frieren` 2.4 s, no-hit query 0.4 s, all sources "ok"); empty-state message; library/anime search ~60 ms | PASS |
| 150 rapid route changes + 8 repeated searches | process alive, no leak (PSS 146→129→124 MB). PASS |
| Background (Home 20 s) → resume; kill -9 → relaunch; 12 open/close cycles | state preserved; PSS flat ≈ 134 MB, 126 views, 1 WebView, 1 activity. PASS |
| Playback (synthetic clip): open, pause/resume, forward/rewind (+29 s / −21 s), Back releases player (`closed` event, AudioTrack gone), settings panel opens | PASS |
| Bad sources: HTTP 404, non-media file, refused port, unresolvable host | each shows a specific message, no crash. PASS |
| Real sources through the real UI: MovieBox film (HEVC DASH, opened in 1.4–5.4 s, resume from saved position, pause/seek/pause, Back to app) and anime episode via anime-sh (AVC, 8 audio tracks, opened in 4.9–9.7 s) | PASS |
| Server lost mid-stream → "Can't play this video — Try again / Close" → server back → Try again → playing | PASS (the card waits for the user rather than silently reconnecting) |
| Process killed during playback, relaunch | PASS |
| Screensaver during 75 s hands-off playback | does not start (`SCREEN_BRIGHT_WAKE_LOCK` held). PASS |
| Memory / CPU / storage | PSS 123–146 MB, RSS ≈ 240 MB, CPU idle ≈ 0 %; storage stable |
| Logcat (`*:W`, whole session, `evidence/tv-logcat-warn-final.txt`) | **0** FATAL/ANR; process exit history contains only `USER REQUESTED` (my force-stops) and WebView sandbox recycling. One app warning: unclosed socket (fixed, see below) |
| Network offline emulation (DevTools) | LIMITED: UI stayed rendered, error-state wording not verified |
| Real Wi-Fi disconnect/reconnect | **NOT RUN**: toggling Wi-Fi would sever the ADB-over-network link the tests depend on |
| ANR traces | none on the device since 2026-10-28 (`/data/anr` has one old file, not readable) |
| Audio/subtitle track *selection* | LIMITED: panel opens (screenshot); selection was verified in the 2026-11-09 player overhaul (docs/TV-PLAYER.md) and not re-driven |
| Pause immediately after a seek on a live stream | observed false in 2 of 5 runs while my harness was being corrected, true in the final run; not reproduced in isolation — **unresolved, probably harness timing** |

## 5. Issues, fixes and verification

| # | Sev | Issue / cause | Fix | Verified |
|---|---|---|---|---|
| 1 | **High** | **Home during playback left the video playing audio invisibly** (`PlayerActivity` had no `onStop`; `dumpsys audio`: AudioTrack `started` 20 s after Home; tracker would also keep counting watch time) | `onStop` pauses the player (emits `pause`) — `PlayerActivity.kt` | On TV: audio → `paused`, `pause` event emitted, return shows paused frame with controls |
| 2 | Medium | Home "Continue watching" cards overflowed on TV: meta row (chip + time + "· 2h 23m left" + "Mark watched") is a non-wrapping flex in a 204 px card; the button sat outside the card on 3 of 5 | `.continue-meta` wraps on TV (`tv.css`, `Media.tsx`); desktop untouched | DOM check: 5/5 → no overflow; screenshot `tv-home-continue-after-fix.png` |
| 3 | Medium | **User-reported:** anime page first view cluttered — 6 text lines, big type, poster bottom-aligned and cut off, focus on "More" | TV-only: poster top-aligned, secondary names/studio/source hidden (desktop keeps them), synopsis 2 lines, Play/Resume row moved under the facts so first focus is the main action, one-row buttons; film/series hero poster top-aligned | before/after screenshots `tv-before-*`/`tv-after-*`; focus now on "Resume" |
| 4 | Medium | `test_start_bind_single_instance_stop` failing since 2026-11-07: Windows 11 build 26300 + psutil report a listening socket as `NONE` | test accepts `NONE`+no peer as listening (product behaviour was correct: bound to 127.0.0.1 only) | web suite 209/209 |
| 5 | Medium | Project was not under version control | Git baseline + `.gitignore` | `git log` |
| 6 | Low | `loopback_socket` leaked a socket when the preferred port was busy (Python `ResourceWarning` in logcat) | close on failure (`server.py`) | server tests pass; not separately provoked on device |
| 7 | Low | Kotlin compiler warnings: `UnstableApi` passed as an opt-in marker, deprecated `systemUiVisibility` | **not changed** (no runtime effect; swapping to WindowInsetsController is a risk without benefit on this device) | — |
| 8 | Low | "tv" naming in shared modules; `PlayerActivity` mixes engine and UI | **deferred** to the mobile refactor (needs your approval) | — |

Improvements considered and **not** done (no measurable benefit): caching/network tuning (search 2–3 s dominated by providers; API 40–70 ms), startup (1.1 s/2.6 s acceptable), additional logging (debug logging already present). No speculative refactors.

## 6. Regression test report

| Suite | Result |
|---|---|
| Desktop `Test-WatchTracker.ps1` **before** changes | unit 130 PASS, integration 16 PASS, web 208 PASS + **1 FAIL** (issue 4) |
| Desktop after fixes + cleanup | **unit 130, integration 16, web 209 — all PASS** (`tests/results/summary.txt`) |
| Desktop launch | `Start-Web.ps1 -Browser none`: HTTP 200 serving the built bundle; `watch doctor`: all checks passed (real mpv playback captured, DB `integrity_check ok`, schema v3); `Stop-Web.ps1` clean. Edge app window itself **NOT RUN** (headless check only) |
| Kotlin `:app:testDebugUnitTest` | 8/8 PASS |
| TV real-device audit (§4) | batch A 27/27, batch B 9/9, network scenario 1/1 PASS |
| `anime-sh` upstream suite, perf suite | **NOT RUN** (long; unchanged code) |
| MovieBox/Rust rebuild | **NOT RUN** (binaries kept; build scripts not edited) |
| Web build | `npm run build` (tsc + vite) PASS, 3×; TV `assembleDebug` + install PASS, 4× |

## 7. Development environment report
Present: Git 2.53, Node 20.20.1 (`D:\Softwares\NodeJS`), Python 3.14 (system, unused) + project Python 3.13/3.11, Java 8 (system, unused), VS Code, portable JDK 21 / Gradle 8.14.6 / AGP 8.13.2 / Kotlin 2.2.21 / Chaquopy 17.2.0 / SDK 36 / build-tools 35 + 36 / NDK r29 / platform-tools 37.0.1 / Rust 1.99.1. Not present: Android Studio, emulator, system images. **Installed during this audit: nothing.** No machine-level environment variables are set (the project uses process-local `scripts\AndroidEnv.ps1`). Virtualization (Hyper-V platform) is active; disk free C: 369 GB, D: 307 GB; RAM 15.7 GB. Details in MOBILE-PLAN §2.

## 8. Mobile development plan
See [MOBILE-PLAN.md](MOBILE-PLAN.md): shared `:core-android` + separate `:tv` and `:mobile` modules, reuse of the whole backend and React app, new touch player UI and phone layout, arm64 build of the bridge and Chaquopy, physical phone required (steps listed), roadmap M0–M6.

## Open items needing your decision
1. Approve the mobile plan (and the `:core-android` extraction + "tv"-name cleanup) before any mobile work.
2. Connect and authorise a phone (MOBILE-PLAN §3).
3. Optional: delete the release Cargo targets (+3.4 GB), install Android Studio, rebuild/install the **release** APK on the TV (wipes TV history because of the signature change — back up first).
4. The TV currently runs the **debug** build with these fixes; the real-source tests added two watch-history entries on the TV (a MovieBox film and a Frieren episode).
