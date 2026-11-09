# Installation and setup

## Requirements

- Windows 10/11 x64, PowerShell 5.1 (built in).
- `git` (to fetch the two app repositories; already present on this machine).
- Internet access during setup (about 600 MB of downloads, all hash-verified). After setup, local playback and tracking work offline.

Nothing else: there is no system mpv, Python, Rust, Visual Studio, Scoop, winget or package-manager install. Administrator rights are never requested.

## Setup

```powershell
cd D:\Scripts\MAS-CLI
.\Setup-WatchTracker.ps1            # add -WithTests to also prepare the test tooling
```

What it does, in order (re-running is safe; verified steps are skipped):

1. **Pinned downloads** from `config\dependencies.json` go to `tmp\downloads`. Each file's SHA-256 is checked against the publisher's digest before it is extracted with Windows' own `tar.exe`:
   - mpv (shinchiro build, linked from mpv.io) → `vendor\mpv`
   - CPython 3.13 (python-build-standalone) → `vendor\python`
   - yt-dlp → `vendor\mpv\yt-dlp.exe` (lets mpv open streaming web pages)
   - ffmpeg → `vendor\ffmpeg` (anime-sh downloads, test-video generation)
   - Rust 1.99.1 `x86_64-pc-windows-gnullvm` + llvm-mingw → `tools\` (to build MovieBox-TUI; no MSVC needed)

   The hash of every launched executable is recorded in `data\install-manifest.json`.
2. **mpv configuration**: `src\mpv\portable_config` is copied to `vendor\mpv\portable_config`. Because that folder sits next to `mpv.exe`, mpv runs in portable mode and never reads `%APPDATA%\mpv`. The fontconfig cache is redirected to `cache\fontconfig`. The archive's `mpv-register.bat`, `installer\` and `updater.bat`, which would register file associations or replace the pinned build, are moved to `vendor\mpv\_not-used`.
3. **App sources**: if `apps\anime-sh` or `apps\MovieBox-Tui` is missing, it is cloned at the pinned commit, then `patches\*.patch` is applied. A tree that is already patched is left alone, and a tree with conflicting local changes is reported, never overwritten.
4. **anime-sh** is installed with the bundled Python into `envs\anime-sh` (`pip install --target`; pip cache in `cache\pip`, temp in `tmp\`, user/global pip config ignored).
5. **MovieBox-TUI** is built by `scripts\Build-MovieBox.ps1` into `build\moviebox\moviebox-tui.exe`. The build runs with a minimal PATH (only `tools\`), `CARGO_HOME=tools\cargo-home` and `CARGO_TARGET_DIR=build\moviebox-target`. The first build takes about 5 minutes.
6. **Initialise**: `data\watch.db` (migrated), `config\watchtracker.toml`, and MovieBox's app-local config (self-update off, mpv as player, downloads into `downloads\moviebox`).
7. **Diagnostics**: `watch doctor`.

Useful switches: `-Groups core,streams` (skip ffmpeg/Rust), `-SkipMovieBoxBuild`, `-SkipAnimeSh`, `-Offline` (use only `tmp\downloads`), `-FetchOnly`.

## Using it

| Goal | Command |
|---|---|
| Menu: anime-sh / MovieBox / mpv | `.\Start-WatchTracker.ps1` |
| Play a file or URL, tracked | `.\watch.ps1 play "D:\Path\To\Movie.mkv"` |
| Same, with the bundled player directly | `.\vendor\mpv\mpv.exe "D:\Path\To\Movie.mkv"` |
| anime-sh | `.\run-anime.ps1` (any anime-sh arguments work: `play "title" -e 3`, `continue`, …) |
| MovieBox-TUI | `.\run-moviebox.ps1` |
| Resume something | `.\watch.ps1 resume`, then `.\watch.ps1 resume <id>` |

The background tracker starts on demand: from the launchers, from `watch play`, and from mpv itself (the tracker script starts it when it finds no fresh heartbeat). It exits after an hour without players, unless it was started with `Start-WatchTracker.ps1`, which keeps it running until `.\Stop-WatchTracker.ps1`. If it is not running, nothing is lost: events wait in `data\spool` and any `watch.ps1` command or the next tracker start ingests them.

No terminal needs to stay open during playback. The tracker runs as a hidden `pythonw.exe`, and mpv writes its events whether or not the tracker is running.

## What is *not* tracked

Playback in any other player, including whatever Windows opens when you double-click a video. File associations are deliberately left untouched. If you want double-click tracking, point the association at `vendor\mpv\mpv.exe` yourself; that is your decision and a change to Windows this project will not make.

## Environment containment

The PowerShell entry scripts never assign `$env:` variables. Each child process gets its own environment block. Variables set only for those children:

| Child | Variables |
|---|---|
| anime-sh | `ANIME_SH_HOME=data\apps\anime-sh`, `ANIME_SH_DOWNLOADS__DIR=downloads\anime`, bundled mpv + ffmpeg first on `PATH`, `TMP`/`TEMP=tmp\anime-sh` |
| MovieBox-TUI | `MOVIEBOX_CONFIG_DIR`, `MOVIEBOX_DATA_DIR` (`data\apps\moviebox\…`), `MOVIEBOX_CACHE_DIR=cache\moviebox`, `MOVIEBOX_LOG_DIR=logs\moviebox`, `MOVIEBOX_MPV_PATH=vendor\mpv\mpv.exe`, `TMP`/`TEMP=tmp\moviebox` |
| mpv (from `watch play`) | `TMP`/`TEMP=tmp\mpv` |
| builds | `CARGO_HOME`, `CARGO_TARGET_DIR`, `PIP_CACHE_DIR`, `PIP_CONFIG_FILE=NUL`, `TMP`/`TEMP` |

`.\watch.ps1 audit baseline` followed later by `.\watch.ps1 audit check` verifies that nothing outside the folder changed. It checks the default state folders of mpv, fontconfig, yt-dlp, pip, cargo, anime-sh and MovieBox, plus `%TEMP%`, PATH, Run keys, file associations, scheduled tasks, services and PowerShell profiles.

## Moving the folder

Everything is relative to the folder: the tracker derives paths from its own location, mpv's config uses `~~/` paths, and the Python packages are a relocatable `--target` directory. Stop the tracker, move the folder, and run `.\watch.ps1 doctor`. Two things record absolute paths and refresh themselves on next use: MovieBox's `download_dir` setting (edit it in MovieBox's settings or `data\apps\moviebox\config\config.json`), and file paths remembered in history (they identify where you played something; they are not needed to run).

## Removing it

1. `.\Stop-WatchTracker.ps1`, and close any mpv, anime-sh or MovieBox windows.
2. Delete the folder.

There is nothing else to remove: no registry entries, services, scheduled tasks, PATH changes, shortcuts or files under the user profile. Back up `data\` first if you want to keep your history.
