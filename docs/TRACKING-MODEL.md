# Tracking model and accuracy limits

## What is observed, and where

`vendor\mpv\portable_config\scripts\watchtracker.lua` is loaded by every bundled mpv, whether you start it directly, through `watch.ps1`, from anime-sh or from MovieBox-TUI. It observes mpv's own properties and events (`time-pos`, `pause`, `paused-for-cache`, `speed`, `duration`, `seek`, `playback-restart`, `eof-reached`, `start-file`, `file-loaded`, `end-file`, `shutdown`). It needs no IPC socket, no network access and no shared endpoint.

- **Player instance**: one mpv process. Its id is the start time, PID and 32 random bits, and it gets its own spool file, `data\spool\<instance>.jsonl`.
- **Playback session**: one file played in one instance. A playlist creates one session per file, and switching media ends the current session (reason `stop`) and starts a new one.
- Every line carries `(instance id, sequence number)`, so ingestion is idempotent.

The tracker (`src\watchtracker`) is the **single coordinated writer** of `data\watch.db`. App adapters only touch the apps' own stores, and only while the app is not running (see "Apps" below).

## Three different numbers

| | Meaning | How it is measured |
|---|---|---|
| **Resume position** | Where to reopen: the newest durable position of the title | Position of the latest checkpoint of the most recent *meaningful* session, or app-imported progress if that is newer. Stored with fractional seconds; displayed rounded to the nearest second |
| **Viewing time** | How long you actually watched | Wall-clock time that elapses while the file is *playing*: not paused, not stalled waiting for the network (`paused-for-cache`), not seeking, not at EOF. Monotonic clock. At 2× speed, 10 minutes of viewing covers 20 minutes of content; "content played" is reported separately |
| **Coverage** | Which parts of the video you actually saw | Natural-playback segments in media time. Every frame-to-frame advance of `time-pos` is checked against elapsed time × speed. A seek (or any jump the seek events don't explain) closes the segment, so the skipped range is never inside one. The union of all segments is the coverage; rewatching a part adds nothing new |

Examples (each is an automated test against real mpv):
- Watch 0:00–0:05, seek to 0:40, watch to 0:45, seek back to 0:10, watch to 0:15 → coverage 15 s (0–5, 10–15, 40–45), viewing time ≈15 s, resume 0:15.
- Pause for 5 minutes → viewing time does not change; the pause and resume are recorded as events.
- 2 s at 1×, 6 s at 2×, 2 s at 0.5× → viewing ≈10 s, content played ≈15 s, coverage ≈15 s.
- anime-sh skips the opening (a real seek from 0:02 to 0:05) → those 3 s are not coverage.

Accidental opens don't move your place: a session with less than `min_resume_session_seconds` (3 s) of viewing and no seek is not used as the resume point.

## Completion and rewatches

A session completes the title when it ends (EOF, quit or crash) and **either**:
- **natural end of file** (mpv `end-file` with reason `eof`, or `eof-reached`), **or**
- **natural playback reached the threshold** (default 90 %): the furthest point reached *by playback*, not by a seek, is at least 90 % of the duration.

**And** at least `min_completion_coverage` (default 50 %) of the title was actually played, summed over the sessions since its last completion, so finishing a film in two sittings counts.

Consequences:
- Stopping at 30 % or 89 % never completes; 90 % or EOF does (tested at 30/89/90.5/100 %).
- Skipping end credits after watching most of the film completes it (natural reach ≥ 90 % after the seek).
- Seeking to the end and letting it play out does **not** complete it. The session gets a note such as *"the player reported end of file, but only 10% of the content was actually played (needs 50%), so it is not counted as watched"*.
- **Unknown or unusable duration** (live streams, some web streams): completion is never assumed. The note says so, and position, viewing time and coverage are still recorded.
- Each completion is its own row. Watching a finished title again starts a **rewatch** session; earlier sessions and completions are never changed. `history` shows "watched ×N".
- Episodes are separate media records with their own completions.
- `resume_completed = "restart"` (default) reopens a finished title at 0:00; `"keep"` keeps the last position.

`watch media mark <id>` adds a manual completion (basis `manual`); `--unwatched` removes only manual ones.

## Identity

Priority: (1) explicit identity from the launching app → (2) a known file (content fingerprint: SHA-256 of size + first and last MiB) or a path an adapter registered → (3) parsed title, year, season/episode from file and folder names, accepted automatically only if the duration is compatible (±5 % or 90 s) → (4) a **provisional** record.

- anime-sh passes `anilist:<id>` + episode (and MAL id, titles, format, year, provider). Keys: `anilist:<id>` (series or anime film) and `anilist:<id>:e<n>` (episode).
- MovieBox passes provider + subject id + season/episode, plus title/type/year in its seed file. Keys: `moviebox:<provider>:<subject>` and `…:s<season>e<episode>`.
- Stream URLs are never identity for app playback. For URLs played directly, the sanitised URL is the (provisional) identity.
- Remakes and reboots stay apart (the year is part of the key). Two files with the same parsed name but different durations become separate records and are flagged in `watch pending`. Titles that merely look alike are never merged.
- The same film or show from two MovieBox-TUI providers (MovieBox and 4KHDHub, or two MovieBox dubs) stays two records, one per `moviebox:<provider>:<subject>` key. `src\watchtracker\works.py` groups them into one *work* when reading (same kind, normalised title, agreeing years, no contradicting durations), and the website lists the work once; nothing is merged or rewritten.
- Corrections (`media edit/merge/split/link`) keep every session. Sessions remember the record they were first attributed to.

## URL and token hygiene

The mpv script strips credentials, fragments and every query parameter except a content allowlist (`v`, `list`, `index`, `id`, `ep`, `episode`, `season`, `s`, `e`) **before writing the spool**. That covers the media title too: mpv names web media after the URL, query string included. The tracker sanitises again on ingest, redacts long token-like path segments, and redacts URLs in diagnostics. A URL that needed a stripped token is marked *not replayable*, because the tracker does not keep what it would need to replay it. For streams launched by anime-sh or MovieBox, where the app supplies the identity, only the scheme and host are stored: their paths are short-lived and often signed.

## Durability

**Path of a checkpoint:** mpv samples the position → the Lua script appends a line and flushes it to the OS (`fflush`) → the tracker reads it (every 0.25 s while players are active, every 1 s when idle) → one SQLite transaction (WAL, `synchronous=FULL`, so the commit is fsync'd) applies it together with the new read offset.

**Measured on this machine** (`tests\results\performance.json`):

| | Result |
|---|---|
| Interval between checkpoints during playback | mean 0.99 s, p95 1.00 s, max 1.015 s |
| Position sample → durable commit (steady state) | p50 ≈175–185 ms, p95 ≈285–300 ms, max ≈300–365 ms (across runs) |
| Same, first checkpoint after a player starts | up to ≈1 s: the script holds its first events until its wall clock is anchored, and an idle tracker polls once a second |
| Position lost when mpv is killed (`taskkill /F`) | max 0.8 s, mean 0.38 s over 5 kills |
| Commit duration (fsync included) | p50 4–9 ms, p95 ≈11–12 ms |
| Tracker CPU / memory | ≈0.5–0.6 % of one core, ≈27 MB working set |
| Database growth | ≈110 KB per viewing hour (a session is one row, updated in place); spool ≈1 MB/hour, archived and deleted after 90 days |

**What survives what:**
- **mpv crash or kill:** everything up to the last flushed line; position loss ≤ ~1 s. The session is closed as `crashed` at its last checkpoint time, and no viewing time is invented after it. A torn final line is recorded in `ingest_error` and discarded, not parsed.
- **Tracker crash or kill:** nothing. Uncommitted lines are re-read from the committed offset.
- **Windows crash or power loss:** committed database state survives (fsync'd WAL). Spool lines flushed to the OS but not yet written to disk by Windows *can* be lost, typically the last ≈1–2 s of the session that was playing. The one-second checkpoint interval is a target for normal operation, not a guarantee against power loss or a failing disk.
- **Tracker not running at all:** events queue in `data\spool` indefinitely and are applied on the next start or any `watch.ps1` command.

## Crash recovery and stale data

- At each cycle the tracker checks every active player instance. It uses the PID plus the process creation time and image name, so a recycled PID is not mistaken for mpv. When the process is gone and its spool is fully read, open sessions are closed at their last durable checkpoint.
- Newest wins, by observation time. App-reported progress is imported only when it is newer than anything the tracker observed for that title, by more than 2 minutes (the app and the tracker observe the *same* playback a moment apart; that is one viewing, not two). Canonical progress is written back to an app only when strictly newer than the app's own value.

## Apps

**anime-sh** keeps its own SQLite store (resume, Continue Watching, history, downloads). Before it launches, the tracker writes newer canonical positions into its `progress` table, using anime-sh's own schema and its "never move recency backward" rule. Finished downloads are registered, so playing them directly in mpv is identified as the right episode. AniList sync stays optional and independent: local history is correct with or without an AniList login.

**MovieBox-TUI** keeps `history.json` (Continue Watching, resume), favourites and its own Lua tracker. Its tracker keeps running unchanged. Newer canonical progress is delivered through MovieBox's own inbox (`<data>\playback\*.json`, applied at its next start), and only when MovieBox has no unapplied state of its own for that item.

## Known limits

- Only the bundled mpv is observed. VLC, MovieBox's VLC/Android paths and Windows' default player are not tracked.
- A stream that never reports a duration cannot be completed automatically. Use `media mark`.
- Coverage granularity is frame-level for local files. For network streams that stall, time spent waiting for the network counts neither as viewing nor as coverage.
- Identification of oddly named local files is heuristic; such records are provisional until you confirm or correct them.

## Why a session ended (`playback_session.end_cause`, schema v4)

`natural | next | seek_end | closed | error | crash`, or NULL for sessions recorded before 2026-11-10. It is reported by the player
script (`watchtracker.lua`) with the session end and stored as given; the ingester only adds `crash` for players that vanished.
It explains how a session ended and is shown to the viewer; **completion is still decided by coverage** (`model.evaluate_completion`),
so it can neither create nor remove a completion. Details and the Next / seek-to-end semantics: [PLAYER.md](PLAYER.md).
