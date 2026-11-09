# WP-T: TV playback and tracking (Python side)

Status: done 2026-11-08. Contracts C1 (player host), C2 (tracker), C3 (bridge `stream`), C4 (session info) from `docs\TV.md`.
Desktop behaviour unchanged: with no player host every changed code path is the old one.

## Files

| File | What |
|---|---|
| `src\watchtracker\tvtracker.py` (new) | `TvTracker`: port of `watchtracker.lua` driven by C1 events; also `Clock`, `ManualClock`, `ScaledClock`, `default_spool_dir`, `sanitize_locator` |
| `src\watchweb\tvplayer.py` (new) | `PlayerHost` base, `PlayerHandle`, `HandleProc`, `AndroidPlayerHost`, `FakePlayerHost`/`FakePlayer`, `on_player_event`, `TvAnimePlayer`/`TvAnimeHandle` |
| `src\watchweb\anime.py` | `AnimeService(player_host=)`: `TvAnimePlayer` instead of `MpvPlayer` (still wrapped by `_ObservedPlayer`; no change to the wrapper) |
| `src\watchweb\moviebox.py` | `VideoService(player_host=)`: bridge op `stream` instead of `play`, `_launch_tv`, `_close_stream` (`stream_close`) |
| `src\watchweb\jobs.py` | `Jobs.attach_handle`; monitor treats a `HandleProc` like a process (`since_ms`, player wording) |
| `src\watchweb\app.py` | `WebApp(player_host=)`, `WATCHWEB_PLATFORM=android-tv` creates `AndroidPlayerHost`, C4, `409 not_on_tv`, Stop for any job |
| `tests\web\test_tv_tracker.py`, `test_tv_playback.py` (new) | see Tests |

## How it fits together

`host.open(req, tracking)` -> (1) a previous live item is closed locally with reason `replaced`; (2) the tracker
writes `start` for the new item; (3) Kotlin gets `req` (C1 JSON, no tracking data); (4) Kotlin events arrive through
`on_player_event(json)` on its own thread, are handed to the asyncio loop with `call_soon_threadsafe`, go to
`TvTracker.handle_event` and to the handle's queue. `tracking` stays in Python:
`{"identity": <anime-sh token>}` or `{"moviebox": {provider, subject_id, season, episode}, "meta": {title, stype, release_year}}`.

* anime: `TvAnimePlayer.play()` builds `req` from the anime-sh `Stream` (headers incl. Referer/UA with anime-sh's default
  UA when missing, subtitles, `subtitles_on`, `audio_lang`, `mime` from `StreamKind`, `start_s`) and takes the identity
  from anime-sh's own `identity_option(context)` (the very token it gives mpv). `TvAnimeHandle` implements
  `events()` (-> `position_s/duration_s/paused/eof/reason`, time-pos style: only when the position changes, so
  anime-sh still gives up on a stream that never starts), `seek()` (intro/outro skip), `stop()`, and `_send("quit")`
  / `_proc.pid` for `_ObservedHandle` (job.pid = app pid). Auto-next and stream fallback are anime-sh's own and work
  through the handle (tested).
* movies/series: `_run` calls `stream` (with `caption_id`) instead of `play`, then `_launch_tv` opens the screen with
  url/headers/subtitle file/title/start and the identity of the *release actually opened* (so a fallback to another
  source's copy tracks that copy, as the bridge's `play` does). The job's "process" is a `HandleProc`; an `error`
  before playback (exit code 2) takes the existing `_open_failed` -> `_next_release` path. `stream_close` is sent when
  the item closes.
* jobs: `HandleProc.poll()` is `None` while the handle is alive, else 0 (closed), 2 (never played, error) or 3
  (error while playing). `find_session(pid=os.getpid(), since_ms)` uses the time the handle was created (in the
  tracker's clock) with no slack, because every item shares the app's pid.
* app: C4 `GET /api/v1/session` -> `platform`, `features` (desktop true/true/true/false, TV false/false/false/true).
  TV answers `409 not_on_tv` for `/local*`, `/frame/*`, `/video/download*`, `/video/inspect`, and play targets `local`,
  `download`, and `media` that resolves to a file. `POST /jobs/{id}/stop` works for every kind on the TV.

## Mapping Lua -> tvtracker

| watchtracker.lua | tvtracker |
|---|---|
| spool dir: script-opt, `WATCHTRACKER_SPOOL_DIR`, default | `default_spool_dir(paths)`: env, else `Paths.spool`; the host binds it in `WebApp` |
| iid `%Y%m%dT%H%M%SZ-pid-rand8`, one file per mpv | same, per `TvTracker` (= per app process); optional rotation between items (6 h / 8 MB) so finished files can be archived |
| wall/mono anchor, `w`, `wa`, re-anchor 600 s | same (anchor at instance creation, re-anchor after 600 s) |
| `emit`, `fmt`, `seq`, `finite`, flush per line | `_emit` / `_flush` (append, flush every line, retry buffer 20000) |
| `instance` event | first `start_session`; `mpv` field = `tvtracker/1 (native player)`, `src`="tv", extra `proc_start` when `winproc.process_info` knows it |
| `start-file` -> `start` (path sanitized, `ident`, `ident_raw`, playlist 0/1, wd) | `start_session()`; same `sanitize_locator`; identity token/dict decoded like Lua's b64decode |
| `file-loaded` -> `load`, then MovieBox `meta` | C1 `opened` -> `load` (dur, title via `safe_name`, filename = URL basename, net, seekable = duration known, vw/vh from tracks if given) then `meta` |
| `playback-restart` (first) -> `play` + cp | `play` + cp at `opened` (position from `opened.position_s`, else the requested `start_s`), or with the first tick if neither is known |
| `time-pos` observer (active, media, segments, jump = close segment) | `tick` -> `_on_time_pos` (same rules; tolerance `expected*1.5 + 0.6` instead of `+ 0.25` because ticks are 1 s apart) |
| `pause` / `paused-for-cache` / `speed` observers | `pause`/`resume`/`speed` events and the flags in every tick; kinds `pause`, `unpause`, `stall`, `unstall`, `speed` + forced cp (not for stall, as in Lua) |
| `seek` event + `playback-restart` -> `seek` + cp | C1 `seek{from_s,to_s}`: closes segment, then the restart step in one go |
| `eof-reached` -> `eofr` + cp; `end-file` reason `eof` | `ended` -> `eofr`, cp, cp, `end(eof)` |
| `end-file` reason quit/stop/error | `closed{reason}`: `end` with that reason; `error` before `opened` ends the session at once (`loaded=false`, `err`) |
| `start-file` without `end-file` -> `end(replaced)` | host closes the previous item with reason `replaced` before opening the next |
| `shutdown` -> `end(quit)`, `bye` | `TvTracker.close()` (from `WebApp` lifespan end via `host.aclose()`) |
| periodic timer 1 s -> `checkpoint(false)` | each `tick`, throttled to the interval |
| `identity_consumed` | not needed: identity is per item, given explicitly |

## Deviations from the Lua, and why

1. One instance, many sessions (a Python process lives for days; mpv lived for one file). `launcher`/`src` per session come from the identity (`anime-sh`, `moviebox`), else `tv`/`tv-app`.
2. Ticks are 1 s, not per frame. Events carrying a position (pause, seek.from, speed, ended, closed) first account up to that position. A pause or stall noticed only in a tick credits no time if the position did not move.
3. `play` is written at `opened` (not at a "restart"), at the host's position or `start_s`. If the player starts elsewhere (keyframe snap) the first tick is a "jump" and simply opens a new segment: coverage is never invented.
4. `title` events are not emitted (the title is forced by the app); `size`/`fmt_name` absent.
5. No ingester autostart (in-process on the TV).
6. After `ended` the item is finished at once (`eofr`, cp, cp, `end(eof)`) as with `keep-open=no`; a later `closed` is ignored. A screen that does not report `closed` within 3 s after `ended`/`error`, or 5 s after `stop()`, is closed locally.
7. `PlayerHandle.stop()` after `ended` is a no-op, so anime-sh's auto-next does not close and reopen the screen; the next `open()` replaces it.

## Contract notes for the Kotlin side (tolerated extras)

`opened.position_s` (recommended: the real start position), `opened.tracks` (`[{type:"video",width,height}]`), `opened.filename`;
`req.subtitles_on`, `req.subtitles[].forced`. After `ended` the screen should close itself and send `closed`.
Ticks every 1 s while open, including while paused and buffering.
On Android the ingester's `alive(pid, started_at)` must treat the app's own pid as alive and must not apply the
Windows "image name starts with mpv" check (P's POSIX branch has none). On Windows with the default `mpv_instance_alive`
a Python instance would count as dead: tests pass an explicit `alive`.

## Tests (all with `vendor\python\python.exe -m unittest`)

| Run | Result |
|---|---|
| `tests.web.test_tv_tracker` (21 manual-clock tests + 2 mpv comparisons) | 23 OK; the 21 take 0.6 s, the 2 mpv scenarios 12-14 s each |
| `tests.web.test_tv_playback` (anime 7, movies 6 with a bridge double, real bridge `stream` 1, Android host with stubbed `java` 3, desktop unchanged 5) | 22 OK (about 30 s) |
| `tests.web.test_web_api` + `test_web_security` | OK (23 tests) |
| `tests.web.test_web_anime` + `test_web_video` (real mpv, run once) | 31 OK, 131 s; no intermittent failure this time |

Together (tv_tracker + tv_playback + api + security): 68 tests OK in 56 s.

**mpv vs native path** (`MpvVersusTv`): the same scripted viewing (play 3 s, pause 1.5 s, resume, play 2 s, seek to 30, play 3 s,
speed 2 for 2 s, speed 1, seek to 8, play 2 s, quit), once in the bundled mpv with the real `watchtracker.lua`
(driven over IPC, headless), once through `FakePlayerHost` -> `on_player_event` -> `TvTracker`; each into its own
database, real `Ingestor`. Exactly equal: state, end_reason, completed, reached_eof, pause_count, seek_count, source_app, launcher,
locator, identity_json, the sequence of discrete events (`start load play pause unpause seek speed speed seek end`),
media identity `anilist:9201:e1`, segment count. Within tolerance (measured):

| field | mpv | tv |
|---|---|---|
| active_seconds | 11.83 | 12.04 |
| media_seconds | 13.5 | 14.05 |
| last_position | 10.0 | 10.006 |
| segments | (0-5.0) (30-36.5) (8-10.0) | (0-5.01) (30-37.0) (8-10.0) |
| resume_position / coverage | 10.0 / 13.5 | 10.01 / 14.06 |

Second scenario (seek to 52, play out): both `eof`, `reached_eof`, not a completion (coverage rule), positions 59.8 vs 60.0.

Scenarios asserted on expected values (manual clock): play to the end (completion, `anilist:9101:e3`), quit mid-way
(resume point), pause time excluded, buffering excluded, seek forward/back (3 segments, coverage 20 s), speed change
(media = 1.5x active), requested start / first-tick / `opened.position_s` start positions, error before open
(`failed`, `loaded=false`, no second `end`), replaced, crash (no closing events; instance `crashed`, session `crashed`
at the last checkpoint, resume point kept), app shutdown (`quit` + `bye`), lost `opened`, spool line shape, 1 s checkpoint
rate, no writes while idle, one file per instance and `WATCHTRACKER_SPOOL_DIR`, anime-sh and MovieBox identities
(`moviebox:moviebox:<subject>[:s1e2]`, meta right after `load`), bad identity token.

Playback wiring (FakePlayerHost, time scale 4): anime intro skip through the handle, auto-next, per-episode sessions with
eof and coverage excluding the intro, request JSON, Now Playing, Stop from the page, resume from the tracker and
"start over", an open error followed by anime-sh's retry, `replaced`; movies: `stream` op args, headers, subtitle file,
`moviebox:` identity with meta, resume, Stop + `stream_close`, release fallback after an open error (B fails -> A plays),
failure with no alternative, Stop while still resolving; the same movie flow against the **real bridge** `stream` op
(catalog fakes); C4 and every `not_on_tv` answer; desktop: platform `desktop`, local/downloads reachable, anime still
`MpvPlayer`, non-anime Stop still refused.

## Open issues / not verified

* Not run against the Kotlin player or on the TV: `AndroidPlayerHost` is tested only with a stubbed `java.jclass`. The
  Kotlin event semantics (first tick timing, `opened.position_s`, `closed` after `ended`) are as documented above.
* `GET /api/v1/video/downloads` answers 409 on the TV (as specified); the TV layout must not call it.
* Stop of a job whose item is in `replaced`/finished state is a no-op.
* The fake player's `time_scale` scales the tracker's wall clock too, so test timestamps run ahead of real time.
* `AnimeService.stop()` still replies "quit sent to mpv" on the TV (text only).
* Ingester archiving of the TV spool relies on rotation or `bye`; a process killed without `bye` is recovered as `crashed`
  at the last checkpoint (nothing after it is assumed).
