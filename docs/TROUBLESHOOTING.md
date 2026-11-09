# Troubleshooting

Start with `.\watch.ps1 doctor`. It runs the bundled mpv headless against a generated test source and checks:

- that mpv loaded `vendor\mpv\portable_config` and not `%APPDATA%\mpv`;
- that the tracker script loaded and events arrived with a unique instance id;
- the checkpoint interval it achieved and the end-of-file detection;
- database integrity, foreign keys, writability and schema version;
- the ingest queue and ingest errors;
- anime-sh's resolved player path, state folders and identity hand-off;
- the MovieBox build, its player path, state folders and self-update setting;
- an identity-resolution self-test, and that all runtime locations are inside the folder.

`--quick` skips the playback run; `--json` gives machine-readable output.

| Symptom | Cause / fix |
|---|---|
| `running scripts is disabled on this system` | Use `watch.cmd …` / `Start-WatchTracker.cmd` (process-only bypass), or run `powershell -ExecutionPolicy Bypass -File .\watch.ps1 …` |
| Nothing recorded for a video | Was it played with *this* folder's mpv? Double-clicked files open in Windows' default player and are not tracked. Check `watch status` while playing and `watch doctor` |
| `status` says the tracker is not running | Normal: it starts on demand and exits after an hour idle. Events are queued; `.\Start-WatchTracker.ps1 -NoMenu` keeps it running |
| Wrong or "provisional" title for a local file | `watch media show <id>`, then `watch media edit <id> --title … --year …`, or `merge` into the right record. Better file names (`Title (Year)`, `Show S01E02`) help |
| Two different films merged into one record | `watch media split <session-id> --title "…"` (session ids are in `media show`) |
| A downloaded anime episode played directly shows as a plain video | Run `.\run-anime.ps1` once (it registers anime-sh's downloads), or `watch media link <id> --anilist <id> --episode <n>` |
| A title stopped at 92 % is not marked watched | Less than half of it was actually played (seeks excluded). See the session note in `media show`; `watch media mark <id>` overrides |
| Live stream never "completed" | Unknown duration; completion is never guessed. Use `media mark` |
| anime-sh: "mpv not found" / NullPlayer | Start it through `run-anime.ps1` (which puts the bundled mpv on its PATH), not via a global `anime` command |
| anime-sh: no streams | Provider or network problem, independent of tracking: `.\run-anime.ps1 doctor` |
| Website: "couldn't play … — …" | The text says which case it is (since 2026-10-29). *dubbed yet / no source has this episode*: no provider lists it in that language. Switch Sub/Dub, or wait. *look temporary*: timeouts or dropped connections; it already retried once with a longer search budget, so check the connection. *no source offered a stream this app can play*: every host is unsupported (e.g. anikoto's megaplay servers, encrypted since 2026-09-13). The bracket lists each provider's outcome, and `logs\web.log` records every failed job and anime-sh's provider/resolver lines |
| Anime dub: no subtitles showing | Expected since 2026-11-01 unless the episode has a signs-and-songs track. Most "English" tracks on dubs translate the Japanese script and don't match the dub. The tracks are still loaded: press `j` in mpv to cycle them |
| Anime: a source is missing from the list | The line under the source list says what each provider did: not carried, only other seasons, no answer in time, blocked, or failed. "The page layout has changed" (also in `logs\web.log`) means that provider's parser needs updating; other sources keep working |
| Anime: every stream fails with certificate errors | mpv checks certificates since 2026-11-01, and a network that intercepts TLS makes them fail. Add `args = ["--tls-verify=no"]` under `[player]` in `data\apps\anime-sh\config\config.toml` while on that network |
| Movies: search shows "Still searching…" or "failing repeatedly" | A slow source doesn't hold up the others, and its results arrive when ready. A source that failed 3 searches running is skipped for 5 minutes, then tried again |
| Which source is slow? | `.\vendor\python\python.exe -s -I scripts\provider_timings.py` lists calls, median and 95th percentile per provider, from `logs\web.log` |
| `Stop-Web` closed my anime | Expected: anime-sh runs inside the website, so its player closes with it, with progress saved. MovieBox and local-file players stay open and tracked. Left idle, the site waits for playback to end before exiting |
| MovieBox: plays in VLC, or "player not found" | Start it through `run-moviebox.ps1` (sets `MOVIEBOX_MPV_PATH`). If you chose VLC in its settings, switch back to mpv: VLC playback is not tracked |
| MovieBox resume position older than `watch history` shows | MovieBox applies synced progress at its *next start*; restart it via `run-moviebox.ps1` |
| `restore` refuses a file | The SHA-256 sidecar doesn't match, the integrity check failed, or the schema is unknown; the message says which |
| `ingest errors` in doctor | A corrupt or torn spool line (e.g. a hard kill mid-write). It is recorded and skipped. `SELECT * FROM ingest_error` in `data\watch.db` shows it |
| Want to see the raw events | `data\spool\*.jsonl` (live) and `data\spool\archive\` (finished); one JSON object per line |
| Logs | `logs\daemon.log` (tracker), `logs\web.log` (website, including anime-sh's provider/resolver messages), `logs\moviebox\` (MovieBox). mpv logs only when you add `log-file=…` to `local.conf` |
| Verify nothing leaked outside the folder | `watch audit baseline` once, then `watch audit check` |

## Rebuilding pieces

```powershell
.\Setup-WatchTracker.ps1                     # repairs anything missing; verified parts are skipped
.\scripts\Build-MovieBox.ps1                 # rebuild MovieBox-TUI only
.\watch.ps1 rebuild                          # recompute derived progress
```

## Running the tests

```powershell
.\Setup-WatchTracker.ps1 -WithTests          # once: test tools + MovieBox probe
.\Test-WatchTracker.ps1                      # unit + integration (~5 min, headless)
.\Test-WatchTracker.ps1 -AnimeSh -Perf       # + anime-sh's own suite and performance measurements
```
Results go to `tests\results\summary.txt`.
