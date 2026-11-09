# CLI reference

Run from the project folder: `.\watch.ps1 <command> [options]` (or `watch.cmd …`). Every command accepts `--help`. Commands that read history first ingest any queued player events when the background tracker isn't running, so output is always current. Most listing commands accept `--json`.

IDs: **media id** is the number in the `ID` column; a **session id** is the long id shown by `media show`.

## Playing and resuming

### `play <file-or-url> [--start SECONDS] [--detach] [mpv options]`
Plays with the bundled mpv and waits for it to close, then prints what was recorded.
```powershell
.\watch.ps1 play "D:\Movies\Paprika (2006).mkv"
.\watch.ps1 play "D:\Movies\Paprika (2006).mkv" --start 1122 --fs --volume=60
.\watch.ps1 play "https://www.youtube.com/watch?v=..."     # pages need vendor\mpv\yt-dlp.exe
```
Any option the tracker doesn't recognise and that starts with `--` is passed to mpv. `.\vendor\mpv\mpv.exe <file>` gives the same history records. Both are recorded as source `mpv`, with launcher `cli` or `direct`.

### `resume [<media-id>] [--from-start] [--detach] [-n N]`
Without an id, lists items you stopped part-way, newest first, with the position they will reopen at.

With an id, it opens the item:
- **local files and replayable URLs** open in mpv at the saved position (rounded display, exact seek);
- **anime-sh episodes** open in anime-sh (`anime play anilist:<id> -e <n>`) after the canonical position is synced into anime-sh;
- **MovieBox titles** sync the position into MovieBox and tell you to open it from MovieBox's Continue Watching. MovieBox stream links are short-lived, so only MovieBox can reopen them.

Titles you finished open at 0:00 by default (`resume_completed = "restart"` in `config\watchtracker.toml`; set `"keep"` to keep the last position). `--from-start` always starts at 0:00.

### `launch anime|moviebox|menu [app arguments]`
What `run-anime.ps1`, `run-moviebox.ps1` and `Start-WatchTracker.ps1` use. It ensures the tracker is running, imports new app history and writes newer canonical progress back, runs the app with its contained environment, then ingests the result.

## Status and history

| Command | Shows |
|---|---|
| `status` | Tracker state (pid, heartbeat), queued bytes, database counts, and every player currently playing: title, position, paused/speed, viewing time this session, age of the last checkpoint |
| `history [-n 50]` | Titles by last watched: position/length, % actually seen, total viewing time, status (in progress / watched ×N / rewatching), source |
| `history --incomplete` | Only titles stopped part-way (≥ `resumable_min_seconds` and not completed) |
| `history --type anime\|movie\|series\|video` | Filter: anime = category anime; movie = kind movie; series = TV episodes; video = unidentified |
| `history remove <ID> [--episode-only] [--keep-app] [--yes]` | Delete a title from the watch history: the whole show by default (or one episode), after a confirmation and an automatic backup (`watch restore` undoes it). Also clears it from anime-sh's history, or from MovieBox's when MovieBox is closed. Watchlist entries and the title's identity stay, so watching it again starts a fresh history. Shows removed inside anime-sh (TUI `x`) are removed from this history the next time anime-sh closes or `watch sync` runs. A database that suddenly lost most shows is not treated as removals |
| `history --sessions` | Individual viewings instead of titles: start, positions, viewing time, end reason, completed, rewatch |
| `stats [--period day\|week\|month\|year\|all]` | Viewing time, content time played, sessions, completed movies/episodes, rewatches, by type and by source, most-watched titles |
| `search <query>` | Known media by title or alias (accents and punctuation ignored) |

## Media identity

| Command | Effect |
|---|---|
| `media show <id>` | Identity key, provenance and confidence, external ids (AniList, MAL, MovieBox), aliases, sources (sanitised), resume/coverage/viewing time, watched intervals, every session, completions, open questions |
| `media edit <id> [--title T] [--year Y] [--kind movie\|series\|episode\|video] [--category anime\|tv\|film\|other] [--season S] [--episode E]` | Correct a record; it stops being provisional. Sessions are untouched |
| `media merge <source-id> <target-id>` | Two records are one title: all sessions, completions, sources and aliases move to the target; the source is kept as "merged into" and each session remembers its original record |
| `media split <session-id> [--title T]` | One viewing was misattributed: move it to a new record |
| `media link <id> --anilist N [--episode E]` | Attach a provisional record (e.g. a downloaded anime file) to its AniList identity; merges into the canonical episode |
| `media tag <id> --add a b --remove c` | Tags |
| `media note <id> text…` | Free-text note (empty text clears it) |
| `media mark <id> [--unwatched]` | Mark watched manually (adds a "manual" completion), or remove manual completions. Tracked completions are real viewings and stay |
| `pending` | Identity questions the tracker could not settle (e.g. same file name, different duration) |

Nothing here deletes a viewing session (only `history remove` does, after a backup).

## Watchlist

```powershell
.\watch.ps1 watchlist add Perfect Blue --note "recommended"   # links to a known title when the name matches exactly once
.\watch.ps1 watchlist add "Paprika" --media 12
.\watch.ps1 watchlist list            # --all includes removed entries
.\watch.ps1 watchlist remove 3        # kept as removed, not deleted
```

## Data safety

| Command | Effect |
|---|---|
| `backup [--out FILE]` | Consistent snapshot (SQLite online backup) to `data\backups\watch-<time>.db`, integrity-checked, with a `.sha256` sidecar |
| `restore <backup> [--yes] [--no-replay]` | Validates the backup, stops the tracker, saves `pre-restore-<time>.db`, restores, migrates, then replays archived player events so viewing after the backup is not lost |
| `export --format json\|csv [--out PATH]` | JSON: every table in one file. CSV: one file per table plus a flat `history.csv`. Default location `data\exports\` |
| `rebuild` | Recompute completions and per-title progress from the raw session records |
| `doctor [--quick] [--json]` | End-to-end diagnostics (see TROUBLESHOOTING) |
| `audit baseline` / `audit check [--since "YYYY-MM-DD HH:MM"]` | Verify nothing outside the folder changed |

## Apps and background process

| Command | Effect |
|---|---|
| `sync [anime-sh\|moviebox\|all] [--dry-run]` | Import app history the tracker has not seen; write newer canonical progress back to the apps |
| `start [--no-idle-exit]` / `stop` | Background tracker (`Start-/Stop-WatchTracker.ps1` call these) |
| `ingest` | Ingest queued events now, in this process |
| `daemon` | Run the tracker in the foreground (debugging) |
| `init` | Create database, config and app-local settings (Setup runs it) |

## Settings (`config\watchtracker.toml`)

```toml
[tracking]
completion_threshold = 0.90        # natural playback must reach this fraction ...
min_completion_coverage = 0.50     # ... and this much must actually have been played
resume_completed = "restart"       # or "keep"
min_resume_session_seconds = 3.0   # shorter, seek-free opens do not move the resume point
resumable_min_seconds = 30.0       # below this, not listed as resumable

[ingest]
poll_interval = 0.25               # seconds, while players are active
spool_retention_days = 90          # archived event files

[apps]
sync_anime_sh = true
sync_moviebox = true
```

mpv options: `vendor\mpv\portable_config\local.conf` (yours, never overwritten). Tracker-script options: `src\mpv\portable_config\script-opts\watchtracker.conf`.
