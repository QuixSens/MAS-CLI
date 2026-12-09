# Portable Unified Watch Tracker

One local watch history for everything played through the bundled mpv:

- **anime** through [anime-sh](https://github.com/Anime123450/anime-sh),
- **movies and series** through [MovieBox-TUI](https://github.com/mesamirh/MovieBox-Tui),
- **local files and online streams** played with mpv directly.

It records the resume position, actual viewing time (pauses, seeks and stalls excluded) and which parts you actually watched. It also tracks completions, rewatches and a watchlist. Everything lives in this folder: player, Python, toolchain, apps, configuration, database, logs, caches and backups. Nothing is installed into Windows, and no account or cloud service is involved.

## Quick start

```powershell
.\Setup-WatchTracker.ps1                 # once: fetch, verify, build, initialise (~10 min)
.\Start-WatchTracker.ps1                 # background tracker + menu: anime-sh / MovieBox / mpv

.\watch.ps1 play "D:\Movies\Some Film (2010).mkv"
.\vendor\mpv\mpv.exe "D:\Movies\Some Film (2010).mkv"   # tracked exactly the same way
.\run-anime.ps1                          # anime-sh TUI (or: .\run-anime.ps1 play "frieren" -e 3)
.\run-moviebox.ps1                       # MovieBox-TUI

.\watch.ps1 status                       # what is playing, tracker health
.\watch.ps1 history                      # recent titles (--incomplete, --type anime|movie|series)
.\watch.ps1 resume                       # what you can pick up again; resume <id> opens it
.\watch.ps1 stats --period month
.\watch.ps1 doctor                       # end-to-end self-check
```

**Website** (library, Continue Watching, history, statistics, watchlist, local files, anime through anime-sh, movies & series through MovieBox-TUI):

```powershell
.\scripts\Setup-Web.ps1                 # once (builds the frontend with your installed Node.js)
.\Start-Web.ps1                          # opens it; .\Stop-Web.ps1 stops it
.\Update-Web.cmd                         # later: pull the latest code, rebuild, restart (double-click)
```

It runs on 127.0.0.1 only and plays everything in the same bundled mpv, with the same tracking. See [docs/WEB.md](docs/WEB.md).

If PowerShell refuses to run scripts, use the `.cmd` twins (`watch.cmd status`, `Start-WatchTracker.cmd`, …). They bypass the execution policy for that one process only and change nothing permanently.

## How it works (one paragraph)

`watchtracker.lua` runs inside every bundled mpv, however mpv was started. It writes playback events to a spool file belonging to that mpv process alone (`data\spool\`): about one checkpoint per second while playing, and immediately on pause, seek, speed change, end of file and quit. A small background process, the only database writer, ingests those lines into SQLite (`data\watch.db`). Each event is applied exactly once, in a transaction with the read offset. anime-sh and MovieBox-TUI tell mpv *what* is playing (AniList id + episode; MovieBox subject + season/episode), so history never depends on temporary stream URLs. Before each app starts, newer canonical progress is written back into its own resume data. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/TRACKING-MODEL.md](docs/TRACKING-MODEL.md).

## Documentation

| | |
|---|---|
| [PROJECT-MAP.md](PROJECT-MAP.md) | **Start here for development:** every directory, entry point, build flow, data location, platform dependency |
| [docs/audit/AUDIT-REPORT.md](docs/audit/AUDIT-REPORT.md) | 2026-11 audit: storage, architecture, Android TV real-device tests, fixes, cleanup, mobile plan |
| [docs/INSTALL.md](docs/INSTALL.md) | Installation and setup, moving and removing the folder |
| [docs/CLI.md](docs/CLI.md) | Every command and option |
| [docs/WEB.md](docs/WEB.md) | The local website: use, what it reads and writes, security model, tests |
| [docs/TRACKING-MODEL.md](docs/TRACKING-MODEL.md) | Resume position, viewing time and coverage; completion rules; durability and accuracy limits |
| [docs/BACKUP-RESTORE.md](docs/BACKUP-RESTORE.md) | Backups, restore, exports, recovery |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Problems and fixes |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Reconnaissance findings and the design |
| [docs/MODIFICATIONS.md](docs/MODIFICATIONS.md) | Every change made to anime-sh and MovieBox-TUI, and why |
| [docs/INVENTORY.md](docs/INVENTORY.md) | Downloaded executables, versions, hashes, licenses |
| [docs/TEST-RESULTS.md](docs/TEST-RESULTS.md) | Acceptance tests: passed, failed, not executed; measurements |

## Folder layout

```
apps\          anime-sh and MovieBox-TUI source (pinned commits + integration patches)
build\         locally built MovieBox-TUI (build\moviebox\moviebox-tui.exe) and the website's MovieBox bridge
cache\         pip, cargo build, fontconfig, mpv shader and app caches
config\        watchtracker.toml (settings), dependencies.json (pinned downloads)
data\          watch.db, spool\ (event queue), backups\, exports\, apps\ (app state)
docs\          documentation
downloads\     anime-sh / MovieBox downloads
envs\          anime-sh and its Python packages; web (website backend), web-test (pip --target)
logs\          tracker and MovieBox logs
patches\       the integration changes as git patches
scripts\       helpers used by the entry scripts
src\           tracker source, mpv configuration and tracker script (copied to vendor\mpv)
tests\         unit, integration, website and performance tests (+ results\)
tmp\           downloads cache and temporary files
tools\         Rust + llvm-mingw toolchain (only needed to rebuild MovieBox-TUI)
vendor\        portable mpv (+ yt-dlp), Python, ffmpeg
web\           website frontend source; web\dist is the built site the server serves
```

## Limits worth knowing

- Only playback through **this folder's mpv** is tracked. Double-clicking a video opens whatever player Windows associates with it; this project never changes file associations, so that playback is outside its view.
- "One checkpoint per second" is what normal operation achieves (measured), not a guarantee against a power cut or a failing disk. See [docs/TRACKING-MODEL.md](docs/TRACKING-MODEL.md#durability).
- Streaming sources come and go; anime-sh and MovieBox-TUI need their providers to be reachable. Local tracking, history, resume and statistics work offline.
