# Architecture

## Reconnaissance (what the code actually does)

Inspected at the pinned commits: anime-sh `25213b6` (2026-10-04) and MovieBox-TUI `431ab05` (2026-10-10).

### anime-sh (Python 3.11+, Typer/Textual)
- **Player:** `infra/players/mpv.py` finds `mpv` with `shutil.which` (preferring `mpv.exe` over `mpv.com`) and launches it with a fresh `--input-ipc-server=\\.\pipe\anime-sh-<random>` per episode. Position tracking, resume (`--start`), intro/outro skip (IPC `seek`) and auto-next all run over that pipe.
- **Identity:** `PlaybackService._play_episode` knows the AniList/MAL id and the episode number, but passed only the stream URL and a window title to mpv.
- **State:** `config/paths.py` uses `platformdirs`, which on Windows calls the Known Folder API, so `%LOCALAPPDATA%` overrides don't work. Stores: `anime.db` (progress, history, favourites, downloads, cached AniList metadata) and `cache.db`. Progress is saved every 5 s; completion at 90 %.
- **AniList:** optional; active only after `anime auth login`. Pushes completed episodes.
- **Installers** (`install.ps1`, `run-anime.bat`) use Scoop/winget/`uv tool install`, which are global installs. **Not run.**
- Plugins (providers/resolvers) load through entry points, so the package must be installed with its metadata.

### MovieBox-TUI (Rust 2024, ratatui)
- **Player:** detection order mpv → VLC. `MOVIEBOX_MPV_PATH` / `mpv_path` select the binary. `player::mpv_command` adds `--script=<data>\scripts\moviebox_tracker.lua` and `--script-opts=moviebox-provider/subject_id/season/episode/state_file`.
- **Its tracker:** a Lua script writes a state JSON every 5 s and on pause/EOF. MovieBox writes a seed state (title, type, year) before launching and **reconciles every `<data>\playback\*.json` into `history.json` at startup and after each player exit, then deletes them.**
- **State:** `MOVIEBOX_CONFIG_DIR`, `MOVIEBOX_DATA_DIR`, `MOVIEBOX_CACHE_DIR` are honoured, but `logs_dir()` on Windows always used `dirs::data_local_dir()` (`%LOCALAPPDATA%`), which a patch is needed to fix. Temp files use `std::env::temp_dir()` (honours `TMP`).
- **Self-updater:** downloads and replaces the binary when `auto_update` is on, which would replace the patched local build. It is disabled in the app-local config.
- Players are launched detached (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`), so playback can outlive the TUI.
- No MSVC on this machine, so a Rust build needs a self-contained GNU/LLVM toolchain.

### mpv
- Portable Windows builds: shinchiro/mpv-winbuild-cmake (linked from mpv.io). A `portable_config` folder next to `mpv.exe` makes mpv use only that folder.
- The bundled `mpv\fonts.conf` caches fonts under `%LOCALAPPDATA%\fontconfig`, so it is overridden.
- `%APPDATA%\mpv` already existed on this machine. Portable mode guarantees it is neither read nor written.

## Design

```
            anime-sh ──(AniList id+ep via --script-opts-append)──┐
            MovieBox-TUI ──(its own --script-opts moviebox-*)─────┤
 watch.ps1 play / mpv.exe <file> ─────────────────────────────────┤
                                                                  ▼
                           vendor\mpv\mpv.exe  +  portable_config\scripts\watchtracker.lua
                                                                  │ JSON lines, fflush per write
                                                                  ▼
                           data\spool\<instance>.jsonl   (one file per mpv process)
                                                                  │ idempotent ingest (seq + offset in one txn)
                                                                  ▼
       background tracker (pythonw, single writer) ──► data\watch.db (SQLite WAL, synchronous=FULL)
                                                                  │
         launchers, before starting an app:                       ▼
           anime-sh  ◄── newer progress written to its anime.db progress table
           MovieBox  ◄── newer progress dropped into its playback\ inbox
```

Why this shape:
- **One observer inside mpv** covers all three playback paths with identical semantics, including `mpv.exe` started by hand. App integrations only add *identity*; they don't track.
- **Per-process spool files instead of IPC to a server**: no listener, no port, no shared pipe name to collide on. Nothing is lost if the tracker is down, and crash recovery is straightforward (the file *is* the queue).
- **Single writer** for the canonical database, with idempotent, transactional ingestion. Concurrency between players is only concurrent appends to different files.
- **Write-back only before an app starts, and only through the app's own format.** The tracker and the apps are never two live writers of the same field.

## Database (schema v4: `src\watchtracker\migrations\0001_initial.sql`, `0002_watchlist_identity.sql`, `0003_works.sql`, `0004_end_cause.sql`)

| Table | Purpose |
|---|---|
| `media` | Stable id, kind (movie/series/episode/video), category (anime/tv/film/other), title + normalised title + where the title came from, year, parent/season/episode, duration, **unique identity key**, provisional flag, confidence, provenance, `merged_into` |
| `media_alias`, `media_external_id`, `media_source`, `media_tag` | Alternative titles; AniList/MAL/MovieBox/file-hash ids; files (with fingerprint) and sanitised URLs; tags |
| `player_instance` | One mpv process: pid, version, source app, launcher, status (active/closed/crashed), last applied sequence number |
| `playback_session` | One file in one instance: media, source app, start/end, start/last position (+ when), duration, speed, paused, viewing time, content time, seeks, pauses, state, end reason, EOF, completion (+ basis and note), rewatch, checkpoint latency statistics |
| `session_segment` | Natural-playback intervals |
| `session_event` | Pause/unpause/stall/seek/speed/EOF/load/end, with position and data |
| `completion` | One row per completed viewing (rewatches are separate rows) |
| `imported_progress` | Progress learned from an app's own history |
| `media_progress` | Derived per title: resume, coverage (+ intervals), totals, completion counts. Rebuildable (`watch rebuild`) |
| `work` (+ `media.work_id`, v3) | One canonical record per film / show across sources; see [FILMS.md](FILMS.md) |
| `watchlist`, `pending_reconciliation` | Library state (v2: an entry can name the identity of a title not played yet); identity questions |
| `spool_file`, `ingest_error`, `file_fingerprint`, `app_sync_log`, `kv`, `schema_migrations` | Ingestion bookkeeping, errors (never silent), caches, audit trail, metrics, versions |

Integrity: foreign keys on, parameterised SQL everywhere, `BEGIN IMMEDIATE` transactions, and migrations applied atomically (DDL is transactional in SQLite), each preceded by an integrity-checked backup of an existing database (`data\backups\pre-migration-v<from>-v<to>-<time>.db`). `watch doctor` runs `integrity_check` and `foreign_key_check`.

## Source layout (`src\watchtracker`)

| Module | Responsibility |
|---|---|
| `paths.py`, `config.py`, `db.py` | Locations relative to the folder; settings; connections, migrations, transactions, integrity |
| `ingest.py` | Spool reading, event application, crash finalisation, archiving |
| `model.py`, `progress.py` | Intervals, completion policy, resume policy; derived per-title state |
| `identity.py`, `parse.py`, `sanitize.py` | Identity resolution, name parsing, URL redaction |
| `daemon.py`, `winproc.py`, `proc.py` | Background process, heartbeat, locks, PID-reuse-safe liveness, Ctrl+C-safe child processes |
| `adapters\anime_sh.py`, `adapters\moviebox.py` | App environments, history import, write-back |
| `library.py`, `backup.py`, `doctor.py`, `audit.py`, `launch.py`, `cli.py` | Queries and corrections, backups, diagnostics, containment audit, mpv launching, CLI |

## Website (added 2026-10-21, Phase 1)

```
browser (web\dist) --HTTP 127.0.0.1, session cookie--> src\watchweb (Starlette, envs\web)
    reads:  watchtracker.library (query-only connections)
    writes: watchtracker.library.watchlist_* / mark_watched (their own transactions)
    plays:  watchtracker.actions.resume_plan + watchtracker.launch.spawn_detached -> vendor\mpv\mpv.exe
                                                       | (watchtracker.lua, as for every player)
                                                       v
                                         data\spool -> daemon -> data\watch.db
```

The website adds no second progress writer and no second history: it is a
client of the same library functions as the CLI. `watch resume` and the website
share `actions.resume_plan`; `watch play --detach` and the website share
`launch.spawn_detached`. Details, security model and tests: [WEB.md](WEB.md).

Phase 2 (anime) runs anime-sh's own services in the website process
(`src\watchweb\anime.py`). Phase 3 (movies & series) runs MovieBox-TUI's own
library in a supervised child process:

```
src\watchweb\moviebox.py --JSON lines on stdio--> build\moviebox-bridge\moviebox-bridge.exe
                                                    (src\moviebox-bridge + apps\MovieBox-Tui as a library)
    providers, 4KHDHub resolver, subtitle download, DASH sidecar (the same exe, --proxy-for-vlc)
    player::command(... MovieBox tracker options ...) -> vendor\mpv\mpv.exe (detached)
                                                    | watchtracker.lua      | moviebox_tracker.lua
                                                    v                       v
                                       data\spool -> daemon -> watch.db   data\apps\moviebox\data\playback (MovieBox's inbox)
```

Resume positions go one way only: the tracker's resume point is handed to mpv as
the start; no progress is written by the website. Schema v2 (Phase 3) adds
identity columns to `watchlist` (migration `0002_watchlist_identity.sql`); every
migration of an existing database is preceded by a backup in `data\backups`.
Phase 0 spikes and their evidence: [phase0/PHASE0-REPORT.md](phase0/PHASE0-REPORT.md).

Schema v3 (2026-10-25) adds canonical works: one `work` per film / show that every source's
record links to, a manual-completion-aware status, and film pages with metadata and ratings.
Details, rules and limits: [FILMS.md](FILMS.md).

## Diagrams

Checked against the code 2026-12-02. Components and their files: [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md).

```mermaid
flowchart LR
  subgraph UI
    web["web/src (React)"]
  end
  subgraph site["website process (watchweb)"]
    app["app.py routes"] --> jobs["jobs.py"]
    app --> vid["moviebox.py"] & ani["anime.py"]
  end
  web <-->|"/api/v1 on 127.0.0.1"| app
  vid <-->|JSON lines| br["moviebox-bridge (Rust)"]
  ani --> sh["anime-sh (library)"]
  br -->|starts| mpv
  br -->|DASH| side["sidecar proxy"] --> mpv
  sh -->|"starts + IPC"| mpv
  jobs -->|local files| mpv["mpv + wt-player + watchtracker.lua"]
  mpv -->|events| spool["data/spool/*.jsonl"] --> dmn["tracker daemon (ingest, PlayerWatch)"]
  dmn --> db[("watch.db")]
  app --> db
  app -->|"player_ctl: quit, close, terminate"| mpv
  dmn -->|"PlayerWatch: hung players"| mpv
```

Playback lifecycle:

```mermaid
stateDiagram-v2
  [*] --> resolving: play request (a newer one cancels it)
  resolving --> launching: mpv started, pid known, earlier players ended
  resolving --> resolving: no stream / cannot seek - next release
  launching --> playing: tracker saw the first frame (release_choice recorded)
  launching --> resolving: could not open (exit 2, or the session failed)
  playing --> ended: closed, finished, Stop, or replaced
  playing --> playing: stalled 25 s - source reopened in place (recover.lua)
  playing --> ended: frozen - Stop ladder or PlayerWatch, session kept to its last checkpoint
  resolving --> failed: nothing left to try
```

Continue Watching and quality:

```mermaid
flowchart TD
  C["Continue / History: media id"] --> K["identity_key + keys of the same work on other sources"]
  K --> W{"release_choice? (picked before automatic, newest first)"}
  W -->|"this film / episode"| E["that file"]
  W -->|"another episode of the show"| S["the most similar release of that resolution"]
  W -->|none| L["MovieBox history file, else best graded"]
  E -->|not offered or will not open| S
  S -->|none here| O["same resolution on other sources"] -->|none| N["nearest lower quality"]
  E & S & L & O & N --> P["start at the newest position of any copy; the source must be seekable"]
```
