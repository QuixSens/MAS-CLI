# TV player (Media3) - UI, subtitles, sound profiles, recovery

Added 2026-11-09. Code: `android/app/src/main/kotlin/com/watchtracker/tv/` - `PlayerActivity.kt` (screen, panel, recovery),
`PlayerUi.kt` (controls), `PlayerPrefs.kt` (persisted settings, `wt_player` SharedPreferences), `SoundProfiles.kt` (DSP).
Note: the TV does not use mpv (desktop only); mpv `--af`/`--sub-*` options do not apply here.

## Controls (remote)
Hidden: OK = play/pause + show, Left/Right = scrub +-10/30/60 s (accelerates on hold, one committed seek after 0.55 s),
Up/Down = show controls. Visible: D-pad moves focus (white disc = focused); Left/Right on the bar scrubs. Menu / Settings key =
panel, Captions key = audio+subtitles, Media next = next episode. Back: closes panel level by level (focus returns to the
button that opened it), otherwise leaves the player. Controls auto-hide after 4.5 s of playback; stay while paused/panel/error.
Seek bar shows buffered range and a time bubble; **no preview thumbnails** (streams have no thumbnail track).

## Settings panel
Audio and subtitles, Sound profile, Subtitle style (live sample), Playback speed, Video quality (only if the stream has
several video tracks), Display (fit/fill/zoom), Autoplay next episode (anime). Everything but speed/track choice persists.

## Subtitles
Black box origin (measured): PlayerView used the TV's system caption style (opaque window); ASS `BorderStyle 3` also adds a
BackgroundColorSpan. Fix: own SubtitleView with preset style (off-white, black outline, no window) and removal of
BackgroundColorSpan. "Keep file styling" (default) keeps ASS colours/italics/placement; off = plain text in our style.
Presets: Streaming, Soft shadow, Yellow, Boxed; size 5 steps; position 4 steps. One size for all files (embedded font sizes ignored).
Bitmap subtitles (PGS) are passed through untouched.

## Sound profiles (PCM only; `Original` = passthrough, untouched)
| Profile | What it does |
|---|---|
| Original | No processing; AC3/E-AC3/DTS are passed through to the TV/receiver |
| Balanced | stereo mix, dialogue +2 dB over ITU, EQ +1.5 dB @2.4 kHz, 2:1 compression, limiter |
| Dialogue boost | centre +6 dB (stereo sources: mid +2.5/side -3 dB), +3.5 dB @2.8 kHz, 90 Hz high-pass, bass -2, 3:1 |
| Night mode | 6:1 compression from -34 dB, +11 dB makeup, bass -6, ceiling -3 dBFS |
| Cinema | PCM, channels kept, safety limiter only |
| Music | stereo, ITU coefficients, LFE -6 dB, no compression |
| Custom | dialogue level, dynamic range (5 steps), bass, voice clarity, stereo downmix |
A profile makes the sink refuse passthrough so decoders output PCM; if the device cannot decode the audio as PCM the player
falls back to Original automatically. Changing between pipeline shapes (Original / stereo / multichannel) rebuilds the player at
the current position (~1-2 s); other changes are live. On the BRAVIA the MediaTek DSP AC3 decoder downmixes to stereo itself,
so the DSP receives stereo there (mid/side path); the centre-channel path is unit-tested but not exercised on that TV.

## Recovery
Network/5xx: 3 automatic retries (1.5/3/4.5 s) at the last position, also at once when the network returns; then a card with
Try again / Close. 401/403/410: "link expired" card. 404: missing. Format: unsupported card. Stall > 30 s or no start in 60 s
counts as failure. Failure before playback starts reports `error` at once so the caller can try another source.
Next episode (anime, `may_continue`): at the end a 5 s card (Play now / Cancel); Cancel or autoplay off closes with `quit`
(no `ended`), so anime-sh stops; otherwise `ended` is sent and the screen waits up to 15 s for the next item.

## Known limitations
- No subtitle delay/sync control (Media3 has none).
- Overlapping ASS events inside an MKV: only the latest shows (Media3 1.11); external ASS shows all.
- No preview thumbnails; no previous-episode button; MovieBox series have no auto-next (none existed before).
- Subjective audio quality needs listening; the DSP is verified numerically (`SoundDspTest`) and the pipeline by logcat.
