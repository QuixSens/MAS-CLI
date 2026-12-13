# Android phone app and history sync

Status (2026-12-13): runs on a Galaxy A56 (Android 17), and syncs with the PC through the real Google Drive in both
directions (209 sessions arrived in 15 s; a stop on the phone is on the PC within a minute). What is still untested is
listed at the end.

The phone app is the TV app ([TV.md](TV.md)) built for 64-bit ARM: the same package, backend and player. It notices at
start whether it runs on a TV or a phone.

## Install on a phone

1. Phone: Settings > About phone > tap *Build number* seven times; then Developer options > *USB debugging* on.
2. Connect it by USB and accept the "Allow USB debugging" question on the phone.
3. On the PC:

```powershell
.\scripts\Build-AndroidTV.ps1 -Phone -BuildWeb -Install -Run   # -> build\android\WatchTrackerPhone-debug.apk
```

The APK can also be copied to the phone and opened there. Every phone build (debug or release) is signed with
`data\android\phone.keystore` and is newer than the one before, so each installs over the last and keeps history and
downloads. **Keep that file** (it is in no backup the app makes, and not in git): without it the app must be uninstalled
before another build can be installed. The bridge must be built once:
`.\scripts\Build-MovieBoxBridge-Android.ps1 -Abi arm64-v8a`.

## A file to share

Double-click `Build-Phone-Apk.cmd`: it builds the signed release app as `build\android\Matinee.apk` and uploads nothing.
Other people get no updates by themselves (those come through the owner's own Drive): send them a newer file.

## Update the phone without USB

1. PC: double-click `Update-Phone.cmd`. It builds the release app and uploads it (about 26 MB) to the hidden Drive folder
   the sync uses. Sync must be connected on the PC and the phone.
2. Phone: open the app. A bar above the tabs offers the update; *Update* downloads it, then Android asks whether to
   install it. The first time Android also wants "Allow from this source" for Matinee. Samsung's *Auto Blocker*
   (Settings > Security and privacy) must be off.

**Play Protect** may stop the install. 2026-12-13: its live scan of a build nobody else has answered `POTENTIALLY_UNWANTED`
("This app may be harmful", `generic_malware`, no finding named); the file was byte for byte the one built here. Every
build is a new file, so it can happen again. The viewer then allowed it in that window and it installed over the old version, data kept. The choice is the viewer's, in Play Protect's own window; the app and the
scripts never change Play Protect's settings. Check that the SHA-256 is the published one before going past a warning.

`src\watchtracker\app_update.py`: the PC writes `app-phone-<code>.apk`, then `app-phone.json` (code, name, size, SHA-256),
then removes the older APK. The phone looks every 6 hours while it is open (or *More > Settings > Check for updates*),
downloads in four pieces at once (Drive waits 4-12 s before each answer), goes on with an interrupted download, checks the SHA-256 and gives the file to Android's installer
(`WTNative.installUpdate`). Android refuses an APK signed with another key. Routes `/api/v1/app/update*`, page
`components\AppUpdate.tsx`. The release app cannot be inspected over USB (`run-as`, CDP): for that install a debug build.

## Turn sync on

1. PC website: Settings > Sync > *Connect Google Drive*, allow it in the browser. It uses the Google client already
   entered for My Drive, and asks only for the app's own hidden folder (`drive.appdata`), not for your files.
2. PC: *Add a device* shows a code. Phone: More > Settings and sync > *Scan code*.

While a Google client is in *Testing* mode, Google ends every sign-in after 7 days. This one was published (*In
production*) on 2026-12-13. A sign-in made before that may still end: then connect once more and scan a new code.

## How sync works (`src\watchtracker\sync.py`, `sync_drive.py`)

* Every device writes only its own files, `<device>.<YYYY-MM>.json.gz` (sessions) and `<device>.state.json.gz`
  (removals, manual marks, watchlist, Trakt / TMDB keys), and reads everybody else's. There is no shared file, so there are no conflicts.
* Only facts travel: sessions, marks, removals, the watchlist. Completion and resume points are computed again on each
  device. Titles are matched by `identity_key`.
* Not synced: the chosen release, file paths, stream addresses, merges and splits, notes, tags, settings. The Trakt and TMDB
  keys entered on the Discover page are synced (`catalog_keys.py`, newest change wins, removals too); keys in
  `config\metadata.toml` are not.
* An open page loads again when a round brought something in (`changed_at` in `status.json`, polled through
  `/diagnostics`). On the PC an open page also keeps the tracker running, because it does the syncing (`_keep_syncing`).
* The tracker looks for local changes every 3 s and for other devices every 60 s. On Android a background job
  (`SyncWorker.kt`) also sends after the app is left.
* Sessions from another device hang off a `player_instance` named `sync:<device>` (owner `sync`).
* Files: `data\sync\` (`device.json`, `account.json` = the sign-in, `status.json`). The code shown on the PC is a
  sign-in: it is drawn in the page, never sent anywhere, and hides after two minutes.

## Phone specifics

* Page: `html.phone` (`web\src\phone.css`, `isPhone` / `isApp` in `tv\tv.ts`), bottom tabs `PhoneNav`, `MorePage`.
  Try it in a desktop browser by adding `?phone=1` before the `#`.
* A title whose only copy is on the PC (a file, My Drive) shows "Find a source", which looks for it on the streaming
  sources (`findHref`, `FindPage`) and keeps the resume point.
* Player (landscape): tap shows the controls, double tap left / right seeks 10 s, drag the bar to seek, swipe up / down
  on the left half for brightness and on the right half for volume. Unplugging headphones pauses. **Holding a finger down
  plays at 2x** until it is lifted; pinching fills the screen. No picture-in-picture: the owner does not want it.
  A chosen speed survives reconnects and the next episode. Buffer: 50 to 120 s ahead, 12 s back (`largeHeap`).
* Back: Android 16+ no longer sends the Back gesture as a key. `PlayerActivity.onBack` is reached through the
  `onBackPressedDispatcher` (gesture) and `dispatchKeyEvent` (a remote); keep both.
* Files whose index is only listed in a second SeekHead at the end (most retagged hub-site MKVs): ExoPlayer takes them
  for unseekable and silently starts at 0:00. `MkvIndex.kt` rewrites that entry while the file is read. A stream with no
  index at all is passed over for another release; a saved file asks before starting from 0:00 (`cannotResume`).
* Which release is picked: on a phone 1080p before 4K, and under 3.5 GB when there is one (`moviebox.py` `grade_release`,
  `WATCHWEB_PLATFORM`).
* Dolby / DTS sound is decoded in software when the phone has no decoder for it (`org.jellyfin.media3`, GPL-3.0). It is
  built for Media3 1.9 and used with 1.11.1: every Media3 class and method it uses exists there, and E-AC3 5.1 plays.

## When a link, a host or the network fails

* **Files that cannot seek are never used**, on any device: the bridge takes only mirrors that answer a byte range
  and files that have an index (`mkv_without_index`), and the
  player hands a file that turns out otherwise back (`not_seekable`), after which another release is tried.
* **A source that does not open:** the player stays on "Finding another version…" while Python looks
  (`_next_release`: the same or a higher resolution, any source that has the title).
* **A link that dies while playing** (`PlayerActivity.askForLink`, event `relink`): Python resolves the same release again,
  else another one from the same place in the film. Playback goes on where it was.
* **Next episode:** its release is chosen 4 minutes before the end (`PREPARE_NEXT_S`), then `offerNext` shows Next.
* **Site addresses:** two public lists, each also from jsDelivr when GitHub's raw host is blocked, then the last good
  address, then the built-in one (`hubdomains.py`). Nothing waits for that check at start.
* **DNS:** when the network's DNS fails or gives a block address, names are asked over HTTPS at fixed addresses
  (`dnsfallback.py` for Python, `Net.kt` for the player).
* **Jio mobile:** its DNS answers 49.44.79.236 for blocked names (known to `hubdomains`, `Net.kt` and the bridge), and it drops
  `api.themoviedb.org` even at the right address. TMDB is asked at `api.tmdb.org` first (`metadata.TMDB_HOSTS`), which is also
  the more reliable one on the home line (25 of 25 against 19 of 25).
* **Anime:** once one provider matched a show, the others get 3 s more (`anime-sh` `_first_matches`).

## Downloads (offline)

Title page > the download icon on a release; they are listed under More > Downloads and play from there, and a title's own
Play uses the saved file first. A lost network is waited out, and what was running when the app ended goes on at the next
start. `DownloadService.kt` keeps the app alive meanwhile. The English subtitle is saved with the file where there is one.
Not possible: MovieBox's releases (its file host refuses downloads) and anime (HLS streams, not files).

## Not yet checked on a real phone

The Matinee look, background trailers and a trailer in full screen (2026-12-14: built, not installed) · Pinch to fill (2026-12-13; adb cannot pinch) · Scanning the code with the camera (the scanner opens, and its library read the drawn code in a simulation; pairing was done
by pasting) · the four-piece download on the phone · days of normal use (does the maker's battery saver stop `SyncWorker`?) · the new APK on the TV.
