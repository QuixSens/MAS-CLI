# Desktop player interface (wt-player)

The desktop plays everything in the bundled mpv. Until 2026-11 that was stock mpv with its default on-screen controller
(a thin bar, no menus, no state between episodes). The interface is now a project script, `scripts\wt-player`, that
replaces it. Nothing in the tracking path changed: `watchtracker.lua` still observes the player, and the two scripts
share nothing but mpv itself.

## What was wrong with the old player

| Problem | Why it mattered |
|---|---|
| Stock OSC: tiny controls, no audio/subtitle menus, no speed menu | Choosing a dub or subtitle meant memorising keys |
| Nothing survived to the next episode | anime-sh starts a **new mpv process per episode**: volume, mute, fullscreen, subtitle look and track choice all reset every 24 minutes |
| No next/prev, no intro skip, no sense of "what is this" | The title bar showed a file name or a proxied stream title |
| Silent keys, mpv's OSD text in a corner | No feedback that an action had happened |
| No sound or caption controls | The TV app had sound profiles and caption styles; the desktop had neither |
| Subtitles collided with the control bar | |

## Architecture

```
mpv.exe  --osc=no --osd-level=0 --input-default-bindings=no     (portable_config\mpv.conf)
  ├─ scripts\watchtracker.lua      tracking: spool JSONL -> tracker (unchanged)
  └─ scripts\wt-player\            interface
       main.lua    state, input, menus, layout and drawing, persistence
       nav.lua     provider-independent episode / playlist navigation context
       thumbs.lua  seek-bar thumbnail strips (ffmpeg, cached)
       ass.lua     drawing primitives (ASS vector shapes + text), text measuring
       icons.lua   the icon set, generated as filled shapes on a 24 px grid
       sound.lua   sound profiles -> ffmpeg filter graphs
```

* **One ASS overlay** (`mp.create_osd_overlay`) holds everything: gradient scrims, seek bar, buttons, menus, toasts.
  Vector icons mean every size is crisp and nothing is bundled (no icon font). The frame timer only runs while something
  is visible or animating; when the UI has faded it stops and removes the overlay.
* **Every control calls mpv directly**: seek (`seek N absolute+exact`), `cycle pause`, `aid`/`sid`, `af`, `speed`,
  `volume`, `fullscreen`. State shown on screen is read back from mpv properties each frame, so the UI cannot drift from the
  player.
* **mpv's default bindings are off**; `wt-player` binds a complete set (below) so no key does something silently.

## Controls

Bar: elapsed | seek bar (buffered ranges, chapter ticks, hover preview with chapter title) | remaining (click to toggle total).
Left: play/pause, -10 s, +10 s, previous/next (only when they can act), volume (slider unfolds on hover).
Right: speed, audio, subtitles, sound profile, settings, fullscreen. Top: title and "Episode 3 of 12" / "Season 1, episode 2",
close. Controls fade after 2.6 s without movement; they stay while paused, a menu is open, or you drag.

| Keys | |
|---|---|
| Space / K, click the picture | play / pause (double-click: fullscreen) |
| **hold Space** | plays at 2x until released (after 0.3 s; `hold_begin` / `hold_end` in `main.lua`; never saved as the show's speed) |
| Left / Right, J / L, Shift+Left / Right | seek 5 / 10 / 30 s |
| Up / Down, wheel, M | volume, mute |
| F, F11, Esc | fullscreen / leave |
| N / P (media keys) | next / previous |
| [ ]  Backspace | speed -/+0.25, reset |
| , . | frame step |
| A / C | cycle audio / subtitle tracks |
| Z / X | subtitle delay -/+0.1 s |
| E | cycle sound profile |
| Tab, right-click | settings menu (arrows + Enter navigate it; Esc goes back) |
| I, S, T, ?, Q | statistics, screenshot, keep on top, shortcut list, close |

Menus: **Audio** (tracks, delay), **Subtitles** (tracks, sync, caption style), **Sound profile**, **Speed**, **Settings**
(picture fit/zoom/stretch, chapters, sleep timer, keep on top, remaining-time toggle, statistics, screenshot).

## Sound profiles (ported from the TV player)

Same names and parameters as `SoundProfiles.kt`, expressed as an ffmpeg graph in mpv's `--af`:
`downmix (pan with explicit centre gain) -> highpass -> bass shelf -> 2.4-2.8 kHz speech peak -> acompressor -> alimiter`.

| Profile | Does |
|---|---|
| Original | no processing, surround passes through |
| Balanced (default) | stereo, dialogue +2 dB, 2:1 compression |
| Dialogue boost | centre +6 dB over music/effects, clarity lift, 3:1 |
| Night mode | 6:1 compression, trimmed bass, limiter at -3 dB |
| Cinema | full dynamics, surround kept, limiter only |
| Music | stereo, no compression |
| Custom | dialogue lift 0-9 dB, dynamics Off..Night, bass -6..+4, clarity 0-6, downmix on/off |

For 5.1/5.1(side)/7.1 sources the downmix is a `pan` with the profile's centre/surround gains; stereo and mono sources
use `aformat` plus the same EQ/compressor, so the profile still helps (the dialogue path is the mid signal).

## Caption styles (ported from the TV player)

Presets Streaming, Soft shadow, Yellow, Boxed; five sizes (same ratios as the TV), four positions, and "keep the file's own
styling" (ASS/SSA fonts and colours; off forces the preset). Subtitles are lifted above the control bar while it shows.
Subtitle sync is a stepper (+/-0.1 s) in the subtitle menu and on Z / X.

## State that survives to the next episode

`data\mpv\wt-player.json` (or `%WATCHTRACKER_DATA_DIR%\mpv`): volume, mute, fullscreen, sound profile + custom values,
caption style, preferred audio/subtitle language, remaining-time toggle. Launcher choices always win: anime-sh's
`--alang` for the chosen dub, `--sid=no`, etc. are never overridden by a remembered language.

## What is deliberately limited

* **Skip intro / recap / credits** appears where the file has chapters with such titles, or where you marked the intro for this
  show (Settings > This show). anime-sh already skips intros automatically from AniSkip data inside the player.
* **Picture-in-picture**: not wanted by the owner. "Keep on top" (T) stays.
* **Load errors**: mpv exits when a file cannot open (anime-sh then tries the next host), so there is no window to show an error
  in; the website reports those. Mid-playback stalls show a spinner with the cache percentage and, after 10 s, how to give up.
  Short network interruptions are absorbed by ffmpeg's reconnect (`mpv.conf`: `stream-lavf-o=reconnect=1,...`).
* **Episodes list** exists only where the launcher can start another episode (anime-sh today) or mpv has a playlist. MovieBox
  series and single local files have none; there is no list and no dead button. Episode titles appear when a launcher supplies
  them (`episode_titles` in the identity); anime-sh does not carry titles, so the list shows "Episode N".
* **Thumbnails** are made for local files and plain http(s) files (mp4/mkv). HLS/DASH streams (all of anime-sh's) cannot be
  keyframe-scanned without downloading them, so there the bar shows time and chapter only.

## Playback context and episode navigation

The Lua side knows no provider. A launcher describes the playback in the identity it already gives the tracker
(`--script-opts-append=watchtracker-identity=<base64url JSON>`); `nav.lua` turns it into one context shape.

| Identity field | Meaning |
|---|---|
| `title`, `anilist` | the show; `anilist` (else the lower-cased title) keys per-show preferences |
| `episode`, `episodes`, `last` | this episode, the planned total, the last one that is out (the list stops at `last`) |
| `season` | shown above the list when given |
| `episode_titles` | `{ "1": "Pilot", ... }`, optional |
| `nav: "goto"` | **the launcher will start another episode when asked.** Without it there is no episode list |

Asking = the player sets mpv properties `user-data/wt/skipped = "next"` and `user-data/wt/goto = "<episode>"`. The launcher observes
them over its own IPC, ends this player and starts that episode. anime-sh's patch does exactly that (see `docs/MODIFICATIONS.md`);
a new launcher implements the same two properties and adds `nav` to its identity. mpv playlists use `playlist-play-index` and need
no launcher. Previous restarts the episode when you are more than 10 s in (like a music player), otherwise goes to the one before.

## Why a session ended, and what counts as watched

The tracker script reports a cause with every session end (database migration `0004_end_cause`, column
`playback_session.end_cause`): `natural` (played out), `next` (the viewer navigated away), `seek_end` (jumped or dragged to the end),
`closed` (player closed or stopped part-way), `error`, `crash` (found by the ingester when the player vanished). Sessions recorded
before the migration have NULL: the cause was not captured and is not guessed.

*Completion is unchanged and still decided by how much was actually played* (coverage of natural playback), so pressing Next after
93 % of an episode still counts and dragging to the end after 5 % does not. The cause explains the ending; it never overrides coverage.
anime-sh's own library follows the same rule since the patch: a skipped episode keeps its real resume point and is not synced to AniList.

## Playback preferences

Global (`wt-player.json`): volume, mute, fullscreen, sound profile, caption style, skip interval (5/10/15/30 s), autoplay,
remaining-time toggle, default languages. **Per show** (`series`, key `anilist:<id>` or `title:<name>`): audio and subtitle language,
playback speed, intro range, auto-skip-intro. A show's values win over the global ones; launcher choices (`--alang`) win over both.
Settings > This show lists them and can forget them. Custom shortcuts: `<data>\mpv\wt-keys.json`, e.g.
`{ "wt-fs": "w", "wt-mute": ["u", "y"] }`; action names are the `wt-*` binding names in `main.lua` (`wt-pause`, `wt-fs`, `wt-mute`, `wt-next`,
`wt-prev`, `wt-episodes`, `wt-info`, `wt-sound`, `wt-subs`, `wt-audio` ...).

**Autoplay.** anime-sh rolls on at a natural end. The "Up next" card counts down the last 30 s with *Play now* and *Stay*; Stay (or
Autoplay off in Settings) holds the player 1.5 s before the end instead, so the next episode is your call. **Sleep timer**: 15-60 min
or end of the episode/movie, volume fades over the last 20 s, the remaining time is shown, volume is restored when it pauses.

## Seek-bar thumbnails

First hover on the bar starts one ffmpeg process (keyframes only, 2 threads) that writes a raw BGRA strip of 160x90 frames, one per
`max(4 s, duration/240)`; mpv's `overlay-add` reads single frames from it, so the player holds nothing in memory. Frames are usable
while the strip is still being written. Cache: `cache\mpv\thumbs\<hash(path,size,mtime)>-<interval>.bgra`; a changed file is a new
key, strips older than 45 days are removed and the folder is trimmed to 400 MB (oldest first). Never built for files you do not scrub,
nor for files under 60 s.

## Testing

`tests/mpvui/test_player_ui.py` (15 tests) and `tests/mpvui/test_player_nav.py` (24 tests: navigation, end causes via the tracker spool, thumbnails + cache, per-show preferences, sleep timer, autoplay hold, custom keys; real mpv and ffmpeg). `tests/integration/test_anime_next.py` drives anime-sh's real service with the real player: every control is exercised through mpv's input layer and the effect is
read back from properties (transport, rapid clicks, seek bar, volume/speed, fullscreen round trip, track menus, subtitle sync,
menu/click interaction, chapter skip, all seven sound profiles on stereo and 5.1, persistence, launcher-choice precedence,
next-episode rules). Run: `vendor\python\python.exe -s -m unittest tests.mpvui.test_player_ui -v` (needs `PYTHONPATH=".;src"`).
Test hook: `script-message-to wt_player wt-state` logs the interface state.

## Real-playback verification (2026-11-10 audit)

**Why this section exists.** The earlier suites drove the player with mpv's own `mouse` command or ran headless; menu *clicks*,
real double-clicks and paused navigation were never exercised, and three of them were broken. The control matrix
(`tests/realplay/`, `run_matrix.py`, results in `tests/results/realplay.md`) drives a real mpv window with **real OS input**
(`SetCursorPos`/`mouse_event`/`keybd_event`, the window in the foreground) against real sources and passes a control only when
mpv's own property changed (pause really flipped, `aid`/`sid` really switched, the filter is really in `af`, the position really
landed). It uses your pointer and keyboard while it runs.

### Bugs found by it (all fixed)

| Bug | Effect | Cause |
|---|---|---|
| Menu rows ignored mouse clicks (audio, subtitle, speed, caption, settings entries) | The most visible symptom: menus opened but nothing applied; keyboard Enter worked | The invisible "menu panel" hit area was appended after the rows; hit-testing walks the list from the end, so the panel always won |
| Next / Previous / episode list did nothing while paused | anime-sh never heard the request | A paused mpv does not wake IPC clients for a property a *script* set; the request now un-pauses (the player is being replaced) |
| Double-click on the picture left the video paused | | A real double click delivers two clicks **and** a double-click event; the handler assumed one. It now restores the pause state from before the pair |
| Sleep timer lost when the next episode started | anime-sh starts a new mpv per episode | The deadline is now a wall-clock value in `wt-player.json` and carried over; the volume fade is no longer saved as the volume |
| "This show" rows looked like buttons but did nothing | | Now read-only rows |
| Previews for internet files | A keyframe-only decode still reads the whole file: a MovieBox film would be downloaded a second time (and ffmpeg's TLS rejected the CDN) | Previews only for local files and loopback servers; the reason is logged and shown in statistics |
| Autoplay hold fired once per player | | Re-arms after seeking back |
| Seek controls on an unseekable stream | | Hidden when mpv reports the source not seekable |

### Diagnostics

`scripts\wt-player\diag.lua` writes `logs\mpv\wt-player.log` (rotated at 1 MB): one line per event with time, pid, session id, source
type (`local`, `http`, `hls`, `dash`), component, level and message. Recorded: a start-up line per file (source type and host, format,
duration, seekable, chapters, audio/subtitle counts, navigation kind), capability notes (`cap`: why a control is absent), every
refused mpv command or property write, every Lua error with traceback (deduplicated), and a rejected or dropped audio filter
(the audio then plays unprocessed, with a toast). Never recorded: URLs, query strings, tokens, headers, local paths. Debug
detail (every key/mouse event): `WATCHTRACKER_PLAYER_DEBUG=1`. `watch doctor` reports errors/warnings from this log and, in the deep
check, that wt-player initialised. Cost: nothing per frame; a line is an append.

### Differences between sources (what the matrix showed)

| | Local file | Direct HTTP (MovieBox mp4) | HLS (anime-sh, public HLS) |
|---|---|---|---|
| Seeking | exact | exact, byte-range | exact, slower start; keyframe seek while dragging |
| Duration / chapters | from file | from file (MovieBox: "Chapter NN" only, no intro/credits titles) | duration yes, chapters none |
| Audio tracks | as muxed | one (MovieBox) | many (anime-sh: 9 languages, ids 1-9 differ per show) |
| Subtitles | embedded + external | external SRT passed by the launcher | external ASS passed by anime-sh |
| Seek-bar previews | yes | no (would re-download) | no (cannot keyframe-scan a playlist) |
| Episode navigation | playlist | none (MovieBox's player has no launcher hook) | anime-sh: Next/Previous/list via `user-data/wt` |
| Sound profile | works on 2.0 and 5.1 | 5.1 -> downmix `pan` verified | 2.0 verified |

Audio and subtitle track ids are never assumed: menus list `track-list` and select by the id mpv reports.
`audio-out-params` is the **device** format (a stereo device always shows 2 channels), so profile layout is judged from the filter graph.

### Limitations

* MovieBox series have no in-player next episode: the Rust launcher gives the player no channel to ask for one; the website's
  next-episode button starts a new session. No dead buttons are shown.
* Intro/recap/credits skipping needs chapter titles (none in anime-sh HLS or MovieBox); the per-show intro range covers the rest.
* The matrix needs a person's desktop (real input) and cannot run unattended; `tests\realplay\test_matrix.py` is opt-in (`RP_RUN=1`).

## Picture quality (2026-12-13)

`scripts\picture.lua` decides at start. On mains power with a real graphics card it names that card (`d3d11-adapter`) and turns on the
`high-quality` profile, `video-sync=display-resample` and light debanding; on battery or with only the built-in graphics mpv keeps
its defaults. Measured with a 24 fps film on the 3200x2000 165 Hz screen:

| | time per frame | result |
|---|---|---|
| before (Intel, defaults) | 22 ms (1080p), 28 ms (4K HDR) | no sync to the screen |
| Intel, high quality | 56 ms | too slow (a frame lasts 41.7 ms) |
| RTX 4060, high quality | 3.1 ms (1080p), 5.2 ms (4K HDR) | 0 dropped, 0 delayed |

**Settings > Graphics** in the player: *Best picture* (the above) or *Power saver*, which stays on the integrated graphics even when
plugged in (`graphics` in `wt-player.json`; takes effect with the next video).

The player opens about 1 s later, because Windows has to wake the card. Opt out for good in `local.conf`: `script-opts-append=picture-auto=no`,
or name your own `d3d11-adapter` there. Do **not** name a card in `mpv.conf`: mpv does not start when it is missing.
The network buffer is 512 MiB ahead and 128 MiB back; after a stall it gathers 3 s before going on.

Limits that no setting removes: the picture is only as good as the uploaded file; a single file has no adaptive quality; HDR is
converted on a screen without HDR; the Balanced sound profile mixes surround down to stereo (Original does not).

## Changes 2026-12-02

* **Volume**: one indicator that stays while the volume changes and follows mpv's value whoever changes it (it was a new message per step). The slider opens only over the volume control.
* **Menus**: the control that opens a menu closes it; another one replaces it; any other control, a click outside, `Esc`, right-click, help or a new file closes it. Choosing the ticked row again closes the panel.
* **Closing** (`Q`, window button, `Alt+F4`) is in `input.conf`: it works when the script is busy. A slow open shows a window after 0.8 s and gives up after 60 s with exit code 2 (`wt_player-open_limit`).
* **Stalls** (`recover.lua`): no data for 25 s while playback should run (`wt_player-stall_limit`) reopens the source in place, twice at most; the tracker keeps the item's identity.
* **Rendering**: frames are sent only when they differ, menus at rest are not animated, the shading is in `osd-msg1`. 3200×2000 fullscreen, volume and menus for 30 s: 322 → 392 MB (before: 3.2–5 GB).
* Control pipe `\\.\pipe\watchtracker-mpv-<pid>` unless the launcher opened one. Tests: `tests/mpvui/test_player_robust.py`.
