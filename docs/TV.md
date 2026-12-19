# Android TV app (Phase 1 of TV / mobile)

Status (2026-12-18): **the family TV app** on the user's Sony BRAVIA (`192.168.1.9:5555`), standalone (no PC).
Since 2026-12-18 it is the same design as the phone and computer (the island, the stage with backdrop, logo and
trailer, title pages, YouTube), driven by the remote; it keeps its **own history: no sync with the phone or
computer and no YouTube sign-in** (the user's choice: the TV is for the family). Phone: [PHONE.md](PHONE.md).

## Using it

**Build and install** (on this PC, TV on the same network with ADB debugging on):

```powershell
.\scripts\Setup-AndroidTV.ps1                                  # once (after Setup-WatchTracker.ps1 -Groups android)
.\scripts\Build-MovieBoxBridge-Android.ps1                     # after changes to apps\MovieBox-Tui or src\moviebox-bridge
.\scripts\Build-AndroidTV.ps1 -BuildWeb -Install               # debug APK (the TV's own key: keeps its history)
```

`-Device <ip:5555>` (or `$env:WT_TV_SERIAL`) for another TV; the default is 192.168.1.9:5555. The TV runs the
**debug** build: switching to the release key would mean uninstalling, which deletes its history.
Run the script as `powershell.exe -NoProfile -File ... > log 2>&1` (a PowerShell `*>` redirect turns Vite's
warning into a failure). Web-only changes: `npm run build` in `web\`, then `sh tmp/tvweb.sh` pushes `web\dist`.
The TV needs its own TMDB key for logos, backdrops and trailers: `files/wt/data/web/tmdb.json` (copied from
the PC's `data\web\tmdb.json` over `adb run-as` on 2026-12-18). The release APK is signed with `data\android\wt-release.jks` (password in
`data\android\keystore.properties`); keep both - Android only updates an app signed with the same key.
The APK can also be copied to a USB stick and installed with a file manager on the TV.

**On the TV:** *Matinee* appears in the apps row (Google TV: Apps > Your apps). It starts in about 3 s.
- D-pad moves the white focus ring; a page opens on its main action (Play / Resume / Watch, or the first version
  when it must be chosen). On a card, OK plays; holding OK opens its details.
- Back: closes an open menu, dialog or trailer first; on a tab page it goes up to the island, then to Home; on
  Home it asks "Exit Matinee?"; on a title page it returns to the page before, focus where it was.
- Text fields: OK opens the TV keyboard over the field (the app's own field: `MainActivity.EntryField`); results
  follow the typing; Enter submits, Back closes only the keyboard.
- Player: OK = pause/play, Left/Right = -/+10 s (hold to repeat), Down = audio / subtitles / speed, Back = stop.
  Progress is saved continuously; Home shows "Resume" afterwards.
- Anime: intro skip and the next episode play automatically, as on the PC.

History lives on the TV (`/data/data/com.watchtracker.tv/files/wt/data/watch.db`), separate from the PC's
unless sync is on ([PHONE.md](PHONE.md)). Uninstalling the app deletes it.

## Verified on the BRAVIA (2026-11-08)

| What | Result |
|---|---|
| Start-up | server ready 2.1-2.4 s after launch; Python 3.11 + shims, HTTPS from Python OK |
| Memory | app 179 MB PSS while playing/after play, WebView renderer ~165 MB RSS, bridge ~10 MB; ~800 MB still free |
| D-pad navigation | Home rails, title page, release list, anime discover/search/show, top bar; focus always visible |
| Search | OK opens the keyboard, typed search runs, keyboard closes on Enter |
| Movie (MovieBox catalogue, best release = 4KHDHub MKV, HEVC + 4x E-AC3 5.1 + 2 SRT) | opened in ~4 s, hardware decode; seek +10 s x3, pause, resume, Back: events exact |
| Tracking (movie) | session recorded (3 seeks, 1 pause, quit), Continue Watching "Resume 01:27"; Resume started at 1:27 |
| Anime (Frieren ep 1 via anime-sh: anikoto, hianime, anizone all answering) | opened in ~5 s, English subtitles, **intro skip** seek 0:00 -> 1:36 |
| Auto-next | ep 1 played to the end -> ep 2 opened by itself |
| Tracking (anime) | ep 2 resume 1:21 shown on the show page and Home |
| Crash | app killed during playback -> session closed as `crashed` at its last checkpoint, Resume 1:48 |
| Bridge on the TV (WP-R) | moviebox, fourkhdhub, moviesdrive, movies4u search/releases/stream OK; DASH via sidecar OK |

## Limitations

- The page renders at 1920x1080 (Sony sets a system display override); video plays on its own layer at 4K.
- Versions are chosen for the line (since 2026-12-18): the player measures what the line carries (`LineMeter.kt`,
  kept in `files/wt/data/web/line.json`) and the TV ranks versions that fit a 2.5 h film into 3/4 of it
  (`moviebox.tv_max_bytes`). File hosts differ (an R2 host gave 3.2 Mbit/s while the line gave ~19), so a fast host
  is under-used after a slow one. A version the viewer picks is kept for Resume even if it is too big.
- Some trailers refuse embedding ("This trailer can't be played here."); the stage then shows the backdrop.
- Not on the TV: Local Media (PC files), Downloads, Inspect, sync, YouTube sign-in (age-restricted videos).
- hdhub4u search fails right now on the PC too (site: "no post sitemaps listed"); dudefilms found nothing for
  "Inception" - site-side, not TV-specific. Files on hosts without byte ranges (Skydrop) are never offered, as on the PC.
- `curl_cffi` (browser TLS impersonation, optional in anime-sh) has no Android build; anime-sh falls back to
  httpx. All three anime providers answered on 2026-11-08; a provider that later starts requiring
  impersonation would fail on the TV first.
- A file that seeks past nearly all of an episode is not "watched" (coverage rule) - same as on the PC.
- Exit from the dialog closes the screen; Android stops the background process later (as with any TV app).
- Release builds have no WebView debugging and no debug player hooks; debug builds (`Build-AndroidTV.ps1`
  without `-Release`) do.

Decision record and design contract for every work package follow.

## Decision

The user's TV is Android TV / Google TV, and the app must work **with the PC switched off**: open the app,
browse, play, keep watch progress. A PC-server/relay design was rejected for that reason.

Chosen design ("option B"): **run the existing backend on the TV**.

| Desktop today | On the TV |
|---|---|
| `src\watchweb` (Starlette/uvicorn) + `src\watchtracker` on `vendor\python` 3.13 | The same code on **Chaquopy** (MIT, free) with **Python 3.11** - the newest Chaquopy Python that still supports 32-bit `armeabi-v7a`/`x86`, which many TVs run |
| anime-sh in-process (`envs\anime-sh`) | The same package; `pydantic`/`pydantic_settings` replaced by a small shim (pydantic-core has no Android build anywhere; anime-sh uses pydantic only in `config\schema.py` / `loader.py`) |
| `build\moviebox-bridge\moviebox-bridge.exe` (Rust) | The same crate cross-compiled for `armv7-linux-androideabi` (the TV's only ABI), shipped as `jniLibs/<abi>/libmoviebox_bridge.so` (an executable; extracted because `useLegacyPackaging = true`; executing from `nativeLibraryDir` is allowed on Android 10+) |
| `vendor\mpv` + `watchtracker.lua` -> `data\spool\*.jsonl` | **Media3 ExoPlayer** (hardware decoders; the TV decodes DTS/AC3 itself) and `watchtracker\tvtracker.py`, a port of `watchtracker.lua` that writes the **same** spool lines. The ingester and database are unchanged |
| `web\dist` in an Edge window | The same build in an Android WebView, with a **TV layout** (D-pad spatial navigation, focus rings, 10-foot type). Desktop layout unchanged |

Not on the TV in Phase 1: Local Media (PC files), Downloads, Inspect / frame thumbnails (need ffmpeg).
History starts **empty** on the TV (user's choice). PC <-> TV history sync is a later, optional step
(spool exchange: events are keyed `(iid, seq)` and ingestion is idempotent).

Desktop behaviour must not change. Every change below is either new code, or a platform branch whose
Windows path is byte-for-byte the old behaviour.

## The target TV (read over ADB, 2026-11-08)

Sony BRAVIA 4K VH22 (`192.168.1.8:5555`, ADB debugging enabled by the user): MediaTek MT5895, 4 cores,
**Android 12 (API 31), 32-bit `armeabi-v7a` only**, 3 GB RAM (~880 MB available), 14 GB free storage,
UI 1920x1080 px at density 320 - so the **WebView viewport is 960x540 CSS px** - WebView Chromium 156.
Hardware video decoders: H.264, HEVC, VP9, AV1, Dolby Vision. Audio DSP decoders: AC3, E-AC3, DTS, DTS-HD
(no TrueHD). Consequences: one ABI (`armeabi-v7a`, Python 3.11, Rust `armv7-linux-androideabi`); no
FFmpeg decoder extension (the TV decodes DTS/AC3 itself); no emulator - tests run on the real TV over ADB.

## Toolchain (installed 2026-11-08, all under `tools\`)

| What | Where | How |
|---|---|---|
| Rust Android std (`armv7-linux-androideabi`) | `tools\rust` | `Setup-WatchTracker.ps1 -Groups android` (pinned in `config\dependencies.json`) |
| Python 3.11.18 (Chaquopy `buildPython`) | `tools\python311` | same |
| Temurin JDK 21 | `tools\android\jdk` | same |
| Android command-line tools 23.0 | `tools\android\sdk\cmdline-tools\latest` | same |
| platform-tools, platforms;android-36, build-tools;36.0.0, ndk;29.0.14206865 | `tools\android\sdk` | `scripts\Setup-AndroidTV.ps1` (sdkmanager verifies checksums) |
| Gradle (wrapper download + cache) | `tools\android\gradle-home` | Gradle wrapper |

`. .\scripts\AndroidEnv.ps1` sets `JAVA_HOME`, `ANDROID_HOME`, `ANDROID_USER_HOME`, `ANDROID_AVD_HOME`,
`GRADLE_USER_HOME`, `WT_BUILD_PYTHON` and PATH for the current process only.
Windows feature *Windows Hypervisor Platform* was enabled (admin, user-approved) for an emulator before
the real TV became reachable; it is no longer needed and can be turned off again.

## Runtime layout on the TV

```
/data/data/<pkg>/files/wt/            <- WATCHTRACKER_ROOT (Paths.root)
    config/watchtracker.toml           copied from APK assets on first run (never overwritten)
    data/watch.db, spool/, run/, ...   Paths.data (as on the PC)
    data/apps/anime-sh/, data/apps/moviebox/
    cache/, logs/
    web/dist/                          copied from APK assets when the app version changes
nativeLibraryDir/libmoviebox_bridge.so <- WATCHWEB_BRIDGE_EXE
```

Process: one Android process. Kotlin `App` starts Chaquopy and calls `watchweb.android_host.start(...)`
on a background thread: it starts the in-process ingester thread and uvicorn on `127.0.0.1:47615`
(loopback only - same security model as the desktop), and returns `{port, launcher_secret}`.
`MainActivity` then gets a launch token exactly like the desktop launcher (`POST /_launcher/token` with
the secret) and loads `http://127.0.0.1:<port>/launch?token=...` in the WebView.

## Contracts between work packages

### C1. Player host (Python <-> Kotlin), `src\watchweb\tvplayer.py`

Python side:

```python
class PlayerHost(Protocol):
    def open(self, req: dict) -> "PlayerHandle": ...      # replaces whatever is playing (single screen)

class PlayerHandle:
    alive: bool                                           # False once the player screen closed for this item
    async def events(self) -> AsyncIterator[dict]          # every event below, in order
    def seek(self, seconds: float) -> None
    def stop(self) -> None                                 # like closing mpv: ends with reason "quit"
```

`req` (JSON, also what Kotlin receives):
`{"item_id": str, "url": str, "headers": {name: value}, "title": str, "start_s": float,
  "subtitles": [{"url"|"path": str, "lang": str|None, "label": str, "default": bool}],
  "audio_lang": str|None, "mime": str|None}`

Kotlin -> Python events (JSON, `item_id` on every one), delivered by calling
`watchweb.tvplayer.on_player_event(json_str)`:

| `ev` | fields | meaning (mpv equivalent) |
|---|---|---|
| `opened` | `duration_s` (null if live/unknown), `tracks` | file loaded (`file-loaded`) |
| `tick` | `position_s`, `duration_s`, `paused`, `buffering`, `speed` | every 1 s while the screen is open (`time-pos`, `pause`, `paused-for-cache`) |
| `pause` / `resume` | `position_s` | user paused / resumed |
| `seek` | `from_s`, `to_s` | user or `seek()` command jumped |
| `speed` | `speed` | playback speed changed |
| `ended` | `position_s`, `duration_s` | reached the end (`eof-reached`) |
| `error` | `code`, `message`, `position_s` | could not open / playback failed |
| `closed` | `reason` (`quit` = Back/stop, `replaced` = another open, `error`), `position_s`, `duration_s` | screen closed for this item (`end-file` + shutdown) |
| `relink` | `position_s`, `code` | the address died while playing: Python answers with `relink` (a fresh address) or opens another release |
| `giveup` | | the viewer left while another source was being looked for |

Python -> Kotlin commands: `offerNext(item_id, label)` (an episode follows), `relink(json)` (`item_id`, `url`, `headers`, or
`failed`), `downloads(json)` (what is being downloaded; phone), `open(req_json)`, `seek(item_id, seconds)`, `stop(item_id)` on
`com.watchtracker.tv.PlayerBridge` (static methods, called via Chaquopy `jclass`).

Tests on Windows use `FakePlayerHost` (in `tvplayer.py`) that simulates these events in Python.

### C2. Tracking: `src\watchtracker\tvtracker.py`

A faithful port of `src\mpv\portable_config\scripts\watchtracker.lua` driven by C1 events instead of mpv
properties: same `fmt`, event kinds (`instance`, `start`, `load`, `meta`, `title`, `play`, `cp`, `pause`,
`unpause`, `speed`, `seek`, `eofr`, `end`, `bye`), fields, checkpoint interval, segment and viewing-time
rules, one spool file per player instance in `Paths.spool`. Instance = the app process
(`pid = os.getpid()`, start time from `/proc/self/stat`), so `Ingestor`'s liveness check and the website's
`_find_session(pid, since_ms)` work unchanged. Identity comes in the same shapes the launchers give mpv:
anime-sh's `identity` (base64url JSON), MovieBox's `moviebox-*` script-opts + seed state (title, stype,
year), `source` label (`anime-sh`, `moviebox`).

### C3. Bridge op `stream` (Rust, `src\moviebox-bridge`)

`{"op":"stream","release_id":..,"caption_id"?:..}` -> resolve exactly like `play` (same playback_source,
subtitle download, DASH sidecar) but **launch nothing**; returns
`{"url", "headers": {..}, "title", "year", "stype", "season", "episode", "subtitle_file"|null, "subtitle_url"|null,
  "dash": bool, "via_sidecar": bool, "stream_id"}`; `{"op":"stream_close","stream_id":..}` stops a sidecar.
Same for downloads is not needed on the TV.

### C4. Session info for the UI

`GET /api/v1/session` gains `"platform": "desktop" | "android-tv"` and
`"features": {"local": bool, "downloads": bool, "inspect": bool, "stop_any": bool}`. Desktop values keep
today's behaviour (`local/downloads/inspect: true`).

### C5. TV layout activation (frontend)

TV layout when the WebView's user agent contains `WatchTrackerTV/`, or `session.platform == "android-tv"`,
or `?tv=1` was opened once in a desktop browser (remembered in `localStorage["wt.tv"]`, `?tv=0` clears it -
for development). Otherwise nothing changes.

## Work packages

| WP | Scope (files it owns) | Model |
|---|---|---|
| R | Rust bridge for Android: `apps\MovieBox-Tui` (+ regenerate `patches\MovieBox-Tui--watchtracker.patch`), `src\moviebox-bridge`, `scripts\Build-MovieBoxBridge-Android.ps1` | Sonnet |
| P | Python portability: `watchtracker\winproc.py` (POSIX branch), `paths.py` (`WATCHTRACKER_ROOT`), `daemon.py` (in-process ingester), `watchweb\server.py`, `watchweb\android_host.py`, `android\python-shims\` (pydantic) | Sonnet |
| T | TV playback: `watchtracker\tvtracker.py`, `watchweb\tvplayer.py`, wiring in `watchweb\anime.py`, `moviebox.py`, `jobs.py`, `app.py` (C4) | Sonnet, reviewed by Opus |
| U | TV layout: `web\` only | Sonnet |
| A | Android app: `android\` (Gradle, Kotlin, Chaquopy config, Media3 player), `scripts\Build-AndroidTV.ps1` | Sonnet |
| E | End-to-end tests on the real TV over ADB, report | Opus + Sonnet |

## Log

See "Change log" at the end of this file (appended by each package).

## Change log

- 2026-11-08: toolchain installed (above); `config\dependencies.json` gained group `android`;
  `scripts\AndroidEnv.ps1`, `scripts\Setup-AndroidTV.ps1` added. GitHub's release download edge returned
  504 for an hour; the two GitHub assets were fetched through the GitHub API asset endpoint instead
  (same files, SHA-256 verified against the pins).
- 2026-11-08 (WP-R/P/T/U/A, details in docs\tv\WP-*.md): bridge for armv7 + ops `stream`/`stream_close`;
  POSIX branches, `WATCHTRACKER_ROOT`, in-process ingester, `watchweb.android_host`, pydantic shim;
  `tvtracker` (Lua port, compared against real mpv), `tvplayer`, TV wiring in anime/moviebox/jobs/app;
  TV layout (`web\src\tv\`); Android app (`android\`, Chaquopy 17.2 / Python 3.11, Media3 1.11.1, AGP 8.13.2).
- 2026-11-08, found on the real TV and fixed (none showed in headless Edge):
  - focus sat on `<div id="root">` (the WebView's own choice) and no arrow moved it -> `lost()` treats any
    non-target as lost; a 200 ms safety net re-places focus;
  - after the player closed, focus jumped to a hidden release radio and the page showed stale progress ->
    the app dispatches `wt-resume` on resume; the page re-fetches and returns focus to the pressed control;
  - opening a page with a search field popped up the on-screen keyboard; it then stayed up after searching
    -> fields are read-only until OK, the app exposes one JS call `WTNative.hideKeyboard()`, editing ends
    only on submit / arrowing out (the keyboard toggles window focus, so focusout is no signal);
  - anime had no sources at all: anime-sh finds providers through entry points -> its dist-info is staged;
  - stale `index.html` from the WebView cache after an update -> cache cleared once after new web files;
  - toasts said "mpv"; the empty Home offered "Browse local media"; Settings warned "mpv missing" -> TV wording.
- 2026-12-18, TV overhaul (the TV takes the phone/computer design; old TV pages removed: `TvNav`, `TvHome`,
  `TvSearchPage`, TV hero/tiles/back buttons). Found on the real TV and fixed at the root:
  - Back never reached the page (Android gives it to the Activity) -> `MainActivity.onBack` asks `wtBack()`
    first (layers, typing, tab pages, "exit" on Home);
  - the WebView's keyboard opened and closed at its own moments -> the app types for the page
    (`WTNative.editText` / `wtEntry`), page fields stay read-only;
  - `onPageFinished` (also fired for the page's own address changes) took focus back from the keyboard field and
    left focus on `<div id="root">` -> focus is taken only when the page first shows; nav.ts no longer takes a
    container as "where focus was" and re-focuses the control that lost it;
  - pages started on a filter or a fold while their list loaded -> any `aria-busy` placeholder ahead of the start
    control waits; filters ahead of content are skipped; a disabled main button starts on the first version;
  - the 70 GB 4K remux was chosen and stalled after 11 s -> versions by measured line speed (above);
  - the 200 ms focus poll was replaced by a MutationObserver and focus/visibility events.
- 2026-12-18, held arrow keys: focus ran screens below the page and stayed off-screen after release (a smooth scroll
  restarted on every ~50 ms repeat, and repeats queued faster than the TV draws) -> while a key is held a move waits
  until the previous one is drawn (`drawing` in nav.ts); `tmp/tvdo.py hold:down:4` reproduces a held key over CDP,
  `tmp/probe.js` + `tmp/probesum.js` count off-screen focus.
- 2026-12-18, the same on the real remote (that first fix keyed on `KeyboardEvent.repeat`, which the remote's
  presses did not carry): the page now glides only when no earlier scroll is still under way, else it jumps
  (`scrollPageTo`), and every arrow waits for the last move to be drawn. A second cause: Up on the island (nothing
  above) ran "scroll a bit further up", which replaced the island's scroll-to-top and left the page 3000 px down
  with the highlight at the top. `hold:up:4:fresh` sends presses without the repeat flag; the old code failed it.
