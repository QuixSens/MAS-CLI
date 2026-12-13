# PROJECT-MAP — authoritative overview of this repository

Start with [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md) (what to open for which task); diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#diagrams).

Last verified: **2026-12-02** (layout unchanged since 2026-11-10 audit, see [docs/audit/AUDIT-REPORT.md](docs/audit/AUDIT-REPORT.md)).
Keep this file current: whenever a directory, entry point, build step or data location changes, change it here in the same commit.

## 1. What this is

One local watch tracker with **three front ends over one backend**:

```
                    ┌───────────────────────── shared core (Python + React) ─────────────────────────┐
                    │  src/watchtracker  tracking model, SQLite, ingest, library, works, backup, CLI  │
                    │  src/watchweb      HTTP API + providers (anime-sh, MovieBox bridge, hub sites)  │
                    │  web/src           React/TypeScript UI (desktop layout + `html.tv` TV layout)   │
                    └───────────────┬──────────────────────────────────────────────┬─────────────────┘
        Windows desktop shell       │                                              │     Android shell (TV and phone)
  mpv + Lua observer → JSONL spool  │                                              │  Chaquopy-embedded Python + WebView + Media3
  Edge --app window → 127.0.0.1     │                                              │  (android/, package com.watchtracker.tv)
```

Platform differences are confined to the *player* (mpv on Windows, Media3 on Android) and the *window* (Edge app window vs WebView).
Everything else (database, tracking rules, providers, UI) is the same code.

## 2. Top-level layout

| Path | Role | In Git? | Safe to delete? |
|---|---|---|---|
| `src/watchtracker/` | Core library: `model`, `db` (+`migrations/`), `ingest`, `library`, `works`, `identity`, `progress`, `backup`, `cli`, `player_ctl` (stop / focus / watch mpv), `choices` (remembered releases); `adapters/` (anime-sh, MovieBox); `winproc` (Windows-only); `tvtracker` (Android player events) | yes | no |
| `src/watchweb/` | Website backend (Starlette/uvicorn): `app` (routes), `server`, `launcher`, `anime*`, `moviebox`, `metadata`, `artwork`, `ratings`, `downloads`, `jobs`; `tvplayer` + `android_host` (Android only) | yes | no |
| `src/mpv/` | mpv config, `watchtracker.lua` (playback observer) and `scripts/wt-player/` (the player UI: seek bar, menus, sound profiles, caption styles; see [docs/PLAYER.md](docs/PLAYER.md)), copied into `vendor/mpv` by Setup | yes | no |
| `src/moviebox-bridge/` | Rust crate: JSON-RPC bridge to MovieBox (desktop exe and Android `.so`) | yes | no |
| `src/*_main.py` | Entry points: `watchtracker_main.py` (CLI), `watchweb_main.py` (server), `run_anime_sh.py` | yes | no |
| `web/` | Frontend source (Vite + React + TS). `web/dist` is the built site served by desktop and bundled into the APK | src yes, `dist`/`node_modules` no | `dist`, `node_modules` regenerable |
| `android/` | Gradle project (single module `app`, Kotlin): `App` (backend boot), `MainActivity` (WebView), `PlayerActivity` (+`PlayerUi`, `PlayerPrefs`, `SoundProfiles`, `PlayerBridge`, `MkvIndex`), `SyncWorker` | yes | `app/build`, `.gradle` regenerable |
| `apps/` | Upstream apps at pinned commits (nested git repos): `anime-sh`, `MovieBox-Tui`. Our changes live in `patches/` | no (own repos) | no |
| `patches/` | `*.patch` — every modification to the upstream apps (see `docs/MODIFICATIONS.md`) | yes | no |
| `config/` | `watchtracker.toml` (settings), `dependencies.json` (pinned downloads + hashes), `metadata.toml`, `web-requirements.txt` | yes | no |
| `scripts/` | PowerShell/Python helpers behind the root entry scripts and the Android build | yes | no |
| `tests/` | `unit`, `integration`, `web`, `tv` (real-device), `perf`, `containment`; runner `run_all.py` | yes | no |
| `docs/` | Documentation. `audit/` = 2026-11 audit; `tv/` = TV work packages + screenshots; `phaseN/`, `nuvio/` = historical evidence | yes | historical evidence: keep |
| `spikes/phase0/` | Phase-0 experiments (scripts only; venv/target/state were removed in the cleanup) | scripts only | yes if you accept losing the history of how the design was chosen |
| `data/` | **User data** (see §4). Never commit, never delete | no | **NO** |
| `vendor/` | Portable mpv, ffmpeg, Python 3.13 (`vendor/python`) | no | regenerable via `Setup-WatchTracker.ps1` |
| `envs/` | Python deps: `anime-sh`, `web`, `web-test`, `anime-sh-test`, `android-py311` (Chaquopy build/staging) | no | regenerable |
| `tools/` | Toolchains: `android/` (JDK 21, SDK 36, NDK r29, Gradle), `rust/`, `llvm-mingw/`, `cargo-home/`, `python311/` | no | regenerable but slow (7 GB) |
| `build/` | Outputs: `moviebox/` (desktop TUI exe), `moviebox-bridge/`, `moviebox-test/` (probe exe), `android/*.apk`, cargo `*-target` dirs | no | `*-target` dirs regenerable |
| `cache/`, `tmp/`, `logs/`, `downloads/` | Caches, scratch, logs, anime/movie downloads | no | caches/tmp yes; `downloads/` and `logs/` are yours |
| root `*.ps1` / `*.cmd` | User entry points (see §3) | yes | no |

## 3. Entry points

| Command | Does |
|---|---|
| `.\Setup-WatchTracker.ps1` | One-time: download + verify + build everything (`config/dependencies.json`) |
| `.\Start-WatchTracker.ps1` / `Stop-…` | Background tracker + launcher menu |
| `.\Start-Web.ps1` / `Stop-Web.ps1` (`scripts\Setup-Web.ps1` first) | The website at `http://127.0.0.1:47615` in an Edge app window (profile `data\browser`) |
| `.\watch.ps1 <cmd>` | CLI: `status history resume play stats watchlist doctor …` ([docs/CLI.md](docs/CLI.md)) |
| `.\run-anime.ps1`, `.\run-moviebox.ps1` | anime-sh / MovieBox TUIs with tracking |
| `.\Test-WatchTracker.ps1 [-Only unit\|integration\|web\|perf]` | Desktop test suites → `tests\results\summary.txt` |
| `.\scripts\Build-AndroidTV.ps1 [-Phone] [-BuildWeb] [-Release] [-Install] [-Run] [-Publish]` | Build/install the TV app, or the phone app with `-Phone` (debug by default) |
| `.\scripts\Build-MovieBox.ps1`, `Build-MovieBoxBridge.ps1`, `Build-MovieBoxBridge-Android.ps1` | Rust builds |
| `vendor\python\python.exe -s tests\tv\tv_device_audit.py --only …` | Real-device TV audit (needs `PYTHONPATH=".;src"`; do **not** use `-E`/`-I`) |

## 4. Where data lives

| What | Desktop | Android TV |
|---|---|---|
| Watch database (SQLite, WAL) | `data\watch.db` (migrations in `src/watchtracker/migrations`) | app files `files/wt/data/watch.db` (separate, starts empty — by design) |
| Player event spool | `data\spool\` | in-process queue |
| Backups | `data\backups\daily-*.db` (+`.sha256`) | — |
| Settings | `config\watchtracker.toml` | `files/wt/config/` (copied from the APK) |
| Logs | `logs\` (`web.log`) | `files/wt/logs/web.log` + logcat tags `WT-App WT-Main WT-Player WT-Web` |
| Browser profile / caches | `data\browser`, `cache\web` | WebView cache |
| Release signing | `data\android\wt-release.jks` + `keystore.properties` (**the app's update identity; back up, never commit**) | — |

On-device access: `adb shell run-as com.watchtracker.tv ...` (debug build only).
The TV never depends on the PC; the desktop and TV histories are independent.

## 5. Build and run flows

* **Desktop**: `Setup-WatchTracker.ps1` → `vendor/` + `tools/` + `build/moviebox*` → `Start-Web.ps1` serves `web/dist` through `watchweb`.
* **Frontend**: `cd web; npm run build` (Node at `D:\Softwares\NodeJS`) → `web/dist`.
* **Android**: `Build-AndroidTV.ps1` stages `src/watchtracker`, `src/watchweb`, `envs/anime-sh/anime_sh` and `android/python-shims` into Chaquopy sources, stages `web/dist` + `config` as assets, runs Gradle (`assembleDebug|Release`), copies the APK to `build/android/`. ABI is **armeabi-v7a only** (the BRAVIA); the Rust bridge `.so` is built into `android/app/src/main/jniLibs/` (gitignored). `. .\scripts\AndroidEnv.ps1` sets JDK/SDK/Gradle env for the current process only.
* **Debug↔release APKs have different signatures**: swapping them needs an uninstall, which wipes the TV's history.

## 6. Platform dependencies

| Concern | Windows desktop | Android TV |
|---|---|---|
| Player | mpv (`vendor/mpv`) + Lua → spool | Media3 ExoPlayer (`PlayerActivity`), events → `watchweb.tvplayer` |
| Window | Edge `--app`, profile `data\browser` | WebView in `MainActivity`, local server `127.0.0.1:47615` |
| Backend host | `watchweb_main.py` process | Chaquopy Python 3.11 in the app process (`watchweb.android_host`) |
| MovieBox | `moviebox-bridge.exe` | `libmoviebox_bridge.so` (armv7) |
| Windows-only code | `watchtracker/winproc.py`, `launcher.py` (Edge) | — |
| Android-only code | — | `android_host.py`, `tvplayer.py`, `tvtracker.py`, `android/python-shims` (pydantic shims) |

## 7. Tests

`tests/unit` (137), `tests/integration` (18, plays generated media in real mpv), `tests/web` (209), `tests/mpvui` (39, drives the wt-player UI in real mpv + ffmpeg; not in run_all), `tests/perf`, `tests/tv` (device). Kotlin: `android\gradlew :app:testDebugUnitTest` (8). Last results: [docs/audit/AUDIT-REPORT.md](docs/audit/AUDIT-REPORT.md#6-regression-test-report).

## 8. Conventions and traps

* Python libraries only in project envs; app data stays in this folder; standard tools may be installed system-wide (policy 2026-10-21).
* Spikes/tests use scratch state (`WATCHTRACKER_DATA_DIR`), never the real `data\`.
* `tests/tv` scripts: `PYTHONPATH=".;src"`; MSYS shells need `MSYS_NO_PATHCONV=1` for adb paths.
* Wake the TV (`KEYCODE_WAKEUP`) before player tests — its ambient screensaver starts when idle and covers the app.
* The name "tv" is baked into shared code (`tvplayer`, `tvtracker`, package `com.watchtracker.tv`); see the mobile plan for the rename strategy.
