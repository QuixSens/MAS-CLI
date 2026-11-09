# WP-R: Rust bridge for Android TV (2026-11-08)

## Result

`src\moviebox-bridge` cross-compiles for `armv7-linux-androideabi`, runs on the Sony TV (Android 12, armv7) and
speaks the same JSON-lines protocol. New ops `stream` / `stream_close` (contract C3) added. Windows behaviour unchanged.

## Changes

| File | Change |
|---|---|
| `scripts\Build-MovieBoxBridge-Android.ps1` (new) | NDK cross build, target dir `build\moviebox-bridge-android-target`, copies to `android\app\src\main\jniLibs\armeabi-v7a\libmoviebox_bridge.so`. Same env isolation as the Windows script, plus the NDK clang as linker/CC/AR for the target and the llvm-mingw linker for host build scripts. `--offline --locked` by default (`-Online`, `-UpdateLock`, `-ApiLevel` switches). |
| `src\moviebox-bridge\src\main.rs` | ops `stream`, `stream_close`; streams map (sidecar child + subtitle file); `close_all_streams` at shutdown/stdin close. |
| `apps\MovieBox-Tui\src\net.rs` | `#[cfg(target_os="android")]`: `build_resolver()` uses the public-DNS config (Cloudflare/Google/Quad9, UDP+TCP 53, the existing `fallback_config()`) directly instead of trying `/etc/resolv.conf`. Non-Android path identical. |
| `patches\MovieBox-Tui--watchtracker.patch` | regenerated (`git add -N . && git diff HEAD --binary`); diff vs the old patch is exactly the net.rs hunk. |
| `android\app\src\main\jniLibs\armeabi-v7a\libmoviebox_bridge.so` | build output. |

No `Cargo.lock` change (both `Cargo.lock` files are untouched: nothing new needed fetching; the armv7 build
resolved fully from the existing lock and the cargo-home cache). No new crates.

### `stream` op (as built)
Request `{"op":"stream","release_id":..,"caption_id"?:..}`. Reply:
`url, headers{}, title, year, stype, season, episode, subtitle_file|null, subtitle_url|null, dash, via_sidecar,
stream_id, max_height, source_label, filename, host`. Uses the same `stored` / `details_cached` /
`playback_source` / `download_subtitle_file` / `spawn_sidecar` as `play`; launches no player, writes no seed state file.
Notes: when `via_sidecar` the returned `headers` is `{}` (the sidecar adds them itself; the URL is
`http://127.0.0.1:<port>/...`); otherwise it is the headers the player must send. Non-http(s) URLs are rejected.
`stream_close {"stream_id"}` -> `{"closed": bool}`: kills the sidecar and deletes the downloaded subtitle file
(so the app must have read it before closing; it stays until then). More than 64 un-closed streams: the whole map is closed
(leak guard). All streams closed on `shutdown` and on stdin EOF. If the bridge is killed hard, the sidecar's own idle watchdog ends it.

### Platform review
- dirs / paths: `MOVIEBOX_CONFIG_DIR/DATA_DIR/CACHE_DIR/LOG_DIR` are honoured by `config.rs` before `dirs`; temp via `std::env::temp_dir()` honours `TMPDIR`. Verified on the TV (subtitle written to `$CACHE/subs/`).
- TLS: reqwest `rustls-tls-webpki-roots` + rustls `ring`: no system cert store. Verified (HTTPS to all providers works).
- DASH sidecar: `current_exe()` = `/proc/self/exe` resolves to the .so path on Android; `--proxy-for-vlc` handled by the bridge. Verified on the TV (below).
- Updater: not referenced by the bridge (only the TUI's `main.rs` uses it). Player detection: unused by `stream`.
- mimalloc is already excluded upstream for android; upstream already has several `target_os = "android"` branches.

## Commands

```
powershell -File scripts\Build-MovieBoxBridge-Android.ps1            # offline, --locked
powershell -File scripts\Build-MovieBoxBridge-Android.ps1 -Online -UpdateLock   # first build used these; nothing changed
```
Build: first (cold) 60 s; incremental after the Rust change 19 s. Output: 5,522,072 bytes (5.3 MB), stripped,
`ELF 32-bit LSB pie executable, ARM, EABI5 version 1 (SYSV), dynamically linked, interpreter /system/bin/linker, for Android 24, built by NDK r29`.
Windows: `scripts\Build-MovieBoxBridge.ps1` succeeded (no bridge process was running, so the real
`build\moviebox-bridge\moviebox-bridge.exe` was replaced; `version`, `stream_close`, `shutdown` answered). The bridge crate has no unit tests (`#[test]` count 0), so there was nothing to `cargo test`; I did not run the MovieBox-TUI test suite or the Python suite.

## TV test (Sony Bravia, 192.168.1.8:5555, pushed to /data/local/tmp/wt-bridge-test/, now removed)

Driven by a Python script holding `adb shell ./bridge` stdin open (mkfifo is denied on /data/local/tmp). Env: MOVIEBOX_CONFIG_DIR/DATA_DIR/CACHE_DIR/LOG_DIR and TMPDIR under the test folder. `--version` printed `moviebox-bridge 1.0.0`; started instantly.

| Step | Result | Time |
|---|---|---|
| version | ok | 0.0 s |
| moviebox search "Inception" | ok, "Inception [Hindi]" 2010 etc. | 1.0-1.2 s (incl. DNS + TLS) |
| moviebox releases | ok, several (480p hevc, one `dash:true`) | 0.4 s |
| moviebox stream (non-DASH, release r1) | ok: direct `https://bcdn.hakunaymatata.com/...mp4?sign=...`, headers `{User-Agent}`, title Inception, year 2010, stype 1 | 0.2 s |
| moviebox captions + stream of DASH release with caption | ok: `via_sidecar:true`, url `http://127.0.0.1:33631/https/sbcdn3.hakunaymatata.com/dash/.../index.mpd`, `subtitle_file` `.../cache/subs/Inception_1b48e594.srt` (120 KB, existed), `subtitle_url` set | 0.3 s |
| sidecar (second `bridge` process) | running; GET of the MPD from the TV through it: `200 OK application/dash+xml`, 66,649 bytes | - |
| stream_close | `{"closed":true}`; sidecar process gone; subtitle file deleted (ls: no such file) | 0.0 s |
| fourkhdhub search/releases/stream | ok; 2160p REMUX release; resolved to a workers.dev URL, headers Referer+UA | 1.0 / 0.3 / 6.0 s |
| moviesdrive search/releases/stream | ok -> pixeldrain.dev URL | 2.8 / 0.8 / 4.9 s |
| movies4u search/releases/stream | ok -> pixeldrain.dev URL | 4.4 / 0.9 / 4.9 s |
| dudefilms search "Inception" | ok but `[]` (no hit) | 2.8 s |
| hdhub4u search | error `unavailable: HDHub4u catalog unavailable: parse error: no post sitemaps listed` - identical on the Windows exe, so a site/catalog issue, not Android | 0.9 s |
| shutdown | `"bye"`, exit code 0 | - |

DNS: the Android build never touches resolv.conf; all names resolved through the built-in public resolvers (Cloudflare/Google/Quad9 over port 53), no failure seen. Whether the TV's own DNS is filtered by an ISP was not tested separately (RPZ fallback path is the same code).
Memory (`VmRSS` from /proc, main process): 7 MB idle, 9 MB after 4khdhub, 15-23 MB after moviesdrive/movies4u searches (peak HWM 25 MB); sidecar process 5-6 MB.
Binary size: 5.3 MB (LTO off, strip on).

## Not verified / open
- Actually playing a returned URL in ExoPlayer (WP-A/T/E); pixeldrain / workers.dev URLs are range-capable HTTP, but unplayed.
- hub-site `stream` for series episodes, `kmmovies` (not in the provider test list), failure behaviour when the TV has no network.
- The per-process FD / thread behaviour under Android's app sandbox (tested as the adb `shell` user, not as an app uid). Execution from nativeLibraryDir as an app is by design (Android 10+) but untested here.
- The fixed 64-stream leak guard and `stream_close` of an unknown id (returns `closed:false`, tested on Windows only).
- `Cargo.toml` of the bridge unchanged; hickory `system-config` feature still compiled in (harmless, unused on Android).
