# PROJECT_CONTEXT — read this first

Quick reference for a new session (person or AI agent). Last checked against the code: 2026-12-13.
Directory map: [PROJECT-MAP.md](../PROJECT-MAP.md) · Diagrams: [ARCHITECTURE.md](ARCHITECTURE.md#diagrams) · Details: the linked doc per topic.
This is an index, not a substitute for reading the code you change. Update it when an entry point, a table or a flow below changes.

## What it is
A local watch tracker + website (Windows desktop; the same backend and UI also run inside an Android app, for the TV and the phone). Python 3.13 (Starlette/uvicorn, SQLite), React + TypeScript (Vite), bundled mpv with Lua scripts, a Rust bridge to MovieBox-TUI's engine, and anime-sh as a library. Everything lives in this folder; user data only in `data\`.

## Where to look first

| Task | Look at |
|---|---|
| Player UI, keys, menus, volume | `src/mpv/portable_config/scripts/wt-player/main.lua` ([PLAYER.md](PLAYER.md)); closing keys: `src/mpv/portable_config/input.conf` |
| Stalled streams / slow opens in the player | `wt-player/recover.lua`; open window + limit: `main.lua` ("start-file"); DASH proxy: `apps/MovieBox-Tui/src/proxy.rs` |
| Stopping / focusing / hung mpv | `src/watchtracker/player_ctl.py` (the only place that ends a player; `PlayerWatch` runs in `daemon.py`) |
| yt-dlp kept up to date (YouTube) | `src/watchtracker/ytdlp.py`: daily check (daemon) + check on a failed play, SHA-256 from `SHA2-256SUMS`, one folder per version under `tools\yt-dlp`, previous kept, rollback after 2 failures of a never-worked version; JS engine (deno, node, QuickJS) for YouTube; `mpv_args()`; CLI `watch ytdlp status` / `update` / `rollback`; tests `tests/unit/test_ytdlp_update.py` |
| YouTube (desktop + phone): search, shows, follow, play | `src/watchweb/youtube.py` (yt-dlp `--flat-playlist -J` listings, cached; a playlist is a show: `parse_episodes` numbers from "S01 E02" / "Episode 2" titles, else by position; follows in `data\web\youtube.json`, new episodes from the public RSS feed `feeds/videos.xml?playlist_id=`; `play` = mpv with `ytdlp.mpv_args` + 1080p cap, `--force-ipv4` (googlevideo 403s over IPv6), Next / Episodes menu like hub-site shows, `report_success` / `report_failure` from the job), routes `/api/v1/youtube/*`, play target `{youtube: {video, list}}`; tracking `identity.resolve_youtube` (`youtube:<video>`, show `youtube:list:<playlist>`), resume route `youtube` in `actions.py`; page `web/src/pages/YouTube.tsx` (`#/youtube`, `#/youtube/<playlist>`); tests `tests/unit/test_youtube.py`. Desktop player (`wt-player/main.lua`): Settings > Quality (from mpv's `ytdl/json-subprocess-result`, reload by format id at the same position, saved as `yt_quality` in `data\mpv\wt-player.json` and used as the next cap) and Audio language (only with 2+ languages); one automatic retry at the last position after a load error. Phone: yt-dlp runs in-process (`ytdlp.library` / `extract` from the pure-Python archive; `Build-AndroidTV.ps1` stages it via `ytdlp.fetch_archive` into `assets\wt\vendor\yt-dlp`, `App.kt` refreshes it on update); `_start_native` hands ExoPlayer the HLS master (`native_request`: all heights, yt-dlp's headers, VTT captions en/hi) with one retry and Up next; quality is the player's Video quality page (one row per height). Titles: `YouTube.video_title` is the one source (cached listings, else oEmbed) used by `_prepare` for every play, so mpv, history and Home agree; `repair_titles` renames old "YouTube" rows at startup. Buffering: `BUFFER_ARGS` (60 s ahead, restart at 20 s left, 96 MiB cap; mpv.conf's 512 MiB / unlimited-time cache was the cause of runaway reads; the phone's ExoPlayer was already bounded). Subscriptions: overview (channels strip + 12 latest, more on demand), `#/youtube/<UC id>` channel page, `/youtube/channel`. Build a shareable APK: `Build-Phone-Apk.cmd` -> `build\android\Matinee.apk`. TV: not enabled. Fallback (Phase 3): when mpv / the phone screen cannot open a video the job carries `embed: {fallback}`, `usePlay` asks again with `youtube.embed=true` and the page plays YouTube's frame (`YouTubeScreen` in `components/Trailer.tsx`, store in `player.ts`) as a tracked screen: `tvplayer.WebPlayerHost` (same `TvTracker` spool lines; events `POST /youtube/embed/event`, stop / seek come back in the answer; silent page reaped after ~35 s); its pid is the web server, so `_end_player` / `player_stop` stop the handle, never the pid, and ingest checks `tvtracker/` instances with `native_instance_alive`; channels that forbid embedding (error 101/150) cannot use it. Phase 4: SponsorBlock (`skips`, hash-prefix API, setting `skip_sponsors` in `youtube.json`, Settings switch) skipped by wt-player (`wt-skips` script-opt), the phone (`req.skips`) and the frame; subscriptions without sign-in (`subs` in `youtube.json`: Takeout `subscriptions.csv` import, add by link/@handle, uploads from the `UULF<id>` long-videos feed) |
| Play request → mpv | `src/watchweb/app.py` `play` → `moviebox.py` (`_run`, `_next_release`) / `anime.py` / `jobs.py` (`start_local`, `_watch`) |
| Continue Watching / resume | which title: `app.py` `_resumable`, `watchtracker/library.py`; position: `_video_resume`, `_anime_resume`, `watchtracker/model.py`; route: `watchtracker/actions.py` |
| Remembered quality / source | `src/watchtracker/choices.py` (table `release_choice`), `moviebox.py` (`_wanted`, `similarity`, `_pick_for`), page: `web/src/pages/Video.tsx` |
| What a title is, copies on several sources | `src/watchtracker/identity.py`, `works.py` ([TRACKING-MODEL.md](TRACKING-MODEL.md), [FILMS.md](FILMS.md)) |
| Recording playback | `watchtracker.lua` → `data\spool\*.jsonl` → `watchtracker/ingest.py` → `progress.py` |
| Sources, search, releases | `src/moviebox-bridge/src/main.rs`, `apps/MovieBox-Tui/src/providers/`, `moviebox.py` ([WEB.md](WEB.md)) |
| Hub-site addresses (they move) | `src/watchtracker/hubdomains.py` (two lists + last good + built-in, DNS as the bridge does it, redirects, newN successors); an address whose /sitemap.xml is missing is a landing mirror, not the site; re-checked when a site fails or answers from an old index, and every 12 h: `moviebox.py` `_hub_trouble`. When nothing answers, the last good address stays. File hosts move too (`FILE_HOSTS`: HubCloud, V-Cloud, GDFlix): file ids are the same on every domain, so `hubcloud.rs` `on_either_domain` opens the linked and the current one. Pages go through `fourkhdhub/client.rs` `get_page` (gzip, a second request when one stalls, retry): never a bare `client.get`. Why a mirror failed is in `logs\moviebox\` ("mirror failed"). Sites: 4KHDHub, HDHub4u, MoviesDrive, Movies4u, DudeFilms, KMMovies, VegaMovies, RogMovies (V-Cloud links: `hubcloud.rs` `resolve_vcloud`), ZinkMovies, CineVood. HubCloud search links (MoviesDrive): `hubsite/recover.rs`. File hosts besides HubCloud: `hubcloud.rs` `resolve_gdflix` / `resolve_mcloud` / `resolve_fastdl` / `resolve_vegadrive` (FilePress / GDTOT unsupported: human check / no instant link) |
| Next / previous episode (MovieBox, hub sites) | `moviebox.py` `_follow_episodes` → mpv `user-data/wt/nav` over the per-pid pipe; `wt-player/nav.lua` `from_items`; end of file → next episode, same source, closest quality. While the next one starts, the player shows a loading card fed by `user-data/wt/switch` (`_report_if_failed`); a failure says why and the player keeps listening |
| My Drive / Save to Drive / OlaMovies | `src/watchweb/mydrive.py` (rclone; file id = Google file ID), `olamovies.py` (browser links only, never automate its Turnstile/hold); Drive plays: `identity.resolve_drive` (keys `drive:<title>[:yYYYY][:sN:eN]`, source `other` locator `drive:<id>`), `app.py` `_play_drive`; delete / storage / empty trash: `MyDrive.delete`, `storage`, `empty_trash` (need scope `drive`: `allow_delete` rewrites the scope and re-signs-in); frame previews: `/drive/thumb/<id>` via `Frames.get(url, key=)`; GDFlix redirect hosts: `moviebox.py` `_drive_page`, bridge `drive_page`, engine `GDFLIX_HOSTS` |
| One resume point across copies | `library.py` `_resume_lead` / `resume_copy` (a stop under `resumable_min_seconds` never beats a real position or a completion), `app.py` `_same_item`, `_newest_copy`, `_counts_more` |
| Anime | `src/watchweb/anime.py`, `apps/anime-sh/src/anime_sh/` ([ANIME.md](ANIME.md)) |
| Schema | `src/watchtracker/migrations/` (v5; a copy is made to `data\backups\pre-migration-*` before any change) |
| TV app | `android/`, `src/watchweb/tvplayer.py`, `android_host.py` ([TV.md](TV.md)) |
| Phone app | the same `android/` (`App.instance.isTv`), page `web/src/phone.css`, `PhoneNav` / `MorePage` in `components/Shell.tsx` ([PHONE.md](PHONE.md)) |
| Phone app updates (no USB) | `src/watchtracker/app_update.py`, `Update-Phone.cmd` / `Build-AndroidTV.ps1 -Phone -Publish`, `components/AppUpdate.tsx`; key `data/android/phone.keystore` |
| History sync between devices | `src/watchtracker/sync.py` (what travels, merging), `catalog_keys.py` (Trakt / TMDB keys: files, newest wins), `sync_drive.py` (Google Drive, sign-in, pairing code), thread in `daemon.py`, routes `/api/v1/sync*` in `app.py`, page `components/Sync.tsx`, `SyncWorker.kt` ([PHONE.md](PHONE.md)) |

## Website (web/src) map
Hash routes in `main.tsx` (`#/home`, `find`, `continue`, `history`, `stats`, `watchlist`, `local`, `drive`, `movies`, `series`, `search`, `discover` (TV only; elsewhere it redirects), `title?p=<provider>&s=<subject>`, `work/<id>` film page, `media/<id>`, `anime[/<id>]`, `settings`).

| Page / piece | File |
|---|---|
| Home, Continue, History, Watchlist | `pages/Library.tsx` (Home hero = `Hero`) |
| Movies / Series (filters, rows, "Surprise me"), Search | `pages/Browse.tsx`, `pages/Search.tsx`; server `catalog.py` (`kind_rows`, `browse`, `spotlight`, `looks` = logos, wide art, trailers) |
| Full-width heads, dots, title head | `components/Stage.tsx`, `stage.css`; `Trailer.tsx` (muted background trailer, `Theatre` = trailers on their own), `Look.tsx` (asks for looks in batches), `Cards.tsx`, `MyList.tsx` (the +), `People.tsx`; `player.ts` (trailers stop while something plays) |
| Discover on the TV (movies & series) and "find it on my sources" | `pages/Discover.tsx` (`DiscoverPage`; `KeySetup` = Trakt/TMDB key form; `MovieBoxFront` = no-key fallback; `FindPage` = `#/find?q=&k=&y=`: searches every source, opens the one exact match), server `src/watchweb/catalog.py` (Trakt preferred, else TMDB, else MovieBox; keys in `data\web\trakt.json` / `tmdb.json`, never `config\metadata.toml`, which is tracked) |
| Movie/series title page: hero, episodes, releases list | `pages/Video.tsx` (`ReleaseRow`, `ReleaseList`, `QualityFilter`, `groupReleases`) |
| Release names → readable text | `releases.ts` (`bucket`, `describe`, `leftover`, `titleOf`, `size`) |
| Film page (one film across sources, ratings) | `pages/FilmPage.tsx` (`WatchPanel`, `CopyRow`, `RatingsSection`) |
| Anime discover + title | `pages/Anime.tsx` |
| My Drive page, Drive/OlaMovies panels on title pages | `pages/Drive.tsx` (`DriveRow`, `ElsewherePanels part="drive"/"ola"`) |
| Cards, chips, play buttons | `components/Media.tsx`; small parts (`Menu` ⋯ popover, `Progress`, `Empty`, rails): `components/Bits.tsx`; icons `components/Icon.tsx` |
| API types + fetch, hooks (`useApi`, `usePlay`, toasts) | `api.ts`, `hooks.tsx`; formatting `format.ts`; styles one file `styles.css` |
| TV (D-pad) | `tv/nav.ts` (geometry moves, layers, Back via `wtBack`, typing via `WTNative.editText`), `tv/tv.ts` (`isTv`, `isPhone`, `isApp` = either); the TV uses the same pages as phone and computer (docs/TV.md) |

UI conventions (the owner's preference): minimal, clean, only useful things. **It speaks like a streaming service:** no names of parts, sites' failures, platforms or files in messages. Errors go through `web/src/wording.ts` (`friendly`, `said`); the server's technical text stays for logs and tests. One short line under a page title (or none); explanations go in tooltips or collapsed `<details>`; hide empty/unavailable sections instead of saying "not available"; secondary actions in the ⋯ `Menu`; release-style rows (`.rel`) for lists of files. `.hero-facts` adds its own "·" separators: never type them.
Check a change: `cd web; npx tsc --noEmit -p .; npm run build`, restart the site, screenshot with `tmp\look.py <outdir> desk|phone|tv <route without #/>` (headless Edge, local-only helper). After a layout change also `python -m tests.web.layout_check`: no block of any page may sit on one side of a wide window.

## Look and name
Matinee since 2026-12-14: black and white (`#0b0b0c`, `#f5f3ef`), Instrument Sans, Phosphor icons (`components/Icon.tsx` only), the disc-on-a-horizon mark (`components/Brand.tsx`).
Colour comes from artwork only. "In use" is a filled white pill, or a dot under a player button, never a colour.

Trailers are YouTube frames from `www.youtube-nocookie.com` (allowed in `security.py` and in `MainActivity.kt`). No background trailer on the TV, on mobile data, with
reduced motion, or when turned off in Settings. Pictures always go through the server's image proxy, YouTube's too.

| What | Where |
|---|---|
| Colours, spacing, all page styles | `web/src/styles.css` (`:root` variables, `--accent` #f5f3ef); phone `web/src/phone.css`; TV `web/src/tv/tv.css`, `tv-type.css` |
| Name | `web/src/brand.ts` |
| App frame: top bar, logo, phone bar | `web/src/components/Shell.tsx`, `Brand.tsx`, `web/index.html`, `web/public/favicon.svg` |
| Desktop player | colour table at the top of `src/mpv/portable_config/scripts/wt-player/main.lua` |
| Phone and TV player | `object Ui` in `android/app/src/main/kotlin/com/watchtracker/tv/PlayerUi.kt` |
| App label, icon, TV banner, splash | `AndroidManifest.xml`, `res/drawable/mark.xml`, `ic_launcher_mark.xml`, `res/drawable-anydpi-v26/ic_launcher.xml`, `res/drawable-xhdpi/ic_launcher.png`, `banner.png` |

Change the **shown** name only. Keep the package id `com.watchtracker.tv`, the signing key, the Drive folder / file names (`sync_drive.py`) and the
`data` layout: another package id is another app (no updates, no history), other Drive names break sync between devices.

## Entry points and commands
* Site `Start-Web.ps1` / `Stop-Web.ps1` (port 47615), tracker `Start-/Stop-WatchTracker.ps1`, CLI `watch.ps1` ([CLI.md](CLI.md)).
* Build: `cd web; npm run build` · `scripts\Build-MovieBoxBridge.ps1` (stop the site first) · Android `scripts\Build-AndroidTV.ps1` (`-Phone` for the phone).
* Tests: `Test-WatchTracker.ps1 [-Only unit|integration|web]`; player UI (opens windows): `python -m unittest tests.mpvui.test_player_robust` (also `test_player_ui`, `test_player_nav`; `WT_TEST_MPV_DIR` = a separate mpv folder, so the real player is untouched).
* **Edit → live copy:** `src\mpv\portable_config` → `vendor\mpv\portable_config` (Setup, or `tests.mpvui.driver.sync_config()`); `apps\anime-sh\src\anime_sh` → `envs\anime-sh\anime_sh`; after changing `apps\`, regenerate `patches\` ([MODIFICATIONS.md](MODIFICATIONS.md)). Python changes need a site / tracker restart.
* Config: `config\watchtracker.toml`, `config\metadata.toml`; player state `data\mpv\wt-player.json`. Logs: `logs\web.log`, `daemon.log`, `mpv\wt-player.log`, `moviebox\`.

## Data in one paragraph
`media` (film / series / episode, unique `identity_key`) ← `work` (the same film / show across sources) · `player_instance` (one mpv: pid, owner, ipc_path) → `playback_session` → `session_segment` / `session_event` / `completion` · `media_progress` (derived, rebuilt by `progress.recompute`) · `release_choice` (what release is played, by identity key; a viewer's pick is replaced only by another pick) · `watchlist`, `kv`. Only the ingester writes history; spool lines are idempotent by (instance, seq).

## Decisions that are easy to break
* One film at a time from the website: a new player ends the earlier ones **after** it has started. Closing the website does not stop a film; a player that hangs (window and core dead for 30 s) is ended by the tracker.
* Never open an mpv pipe with a plain `open()` while another thread reads it: writes then block (the 2026-12 anime freeze). Use `player_ctl.request` / `winpipe.WinPipe`.
* The interface draws only what changes, and its full-width shading lives in `osd-msg1`: in the overlay it was re-uploaded every frame (3–5 GB at 3200×2000).
* Only files that can seek are used, on every device: `preflight` in `fourkhdhub/client.rs` wants a 206, and Skydrop / FastDL / Vegadrop are gone (2026-12-13).
* Resuming refuses a source that cannot seek (`need_seek` → `not_seekable`), otherwise the film starts at 0 and overwrites the place.
* An mpv that exits before its pid is known has `UNKNOWN_EXIT`, never 0: the tracker's session decides whether it failed.
* Seasons and episodes on a title page come from TMDB (Trakt as fallback): `catalog.title_info`, `GET /catalog/title`, merged by `officialSeasons()` in `Video.tsx`. The ISP resets many TMDB connections, so each request is retried on its own (`catalog._patient`). A title that cannot be matched with certainty keeps the source's own list.
* A MovieBox stream's "1080p" was a 480p file: resolutions come from the stream's address (docs/MODIFICATIONS.md). Never trust its labels.
* Discover opens a title by name (`FindPage`): "Kota Factory S3" counts as the show; only unclear names ask the viewer.
* `picture.lua` picks the graphics card (the viewer can turn that off: player Settings > Graphics > Power saver); never name one in `mpv.conf` (docs/PLAYER.md, Picture quality).
* No title-specific logic; identity is never a display name or a URL.

## Known limits
Hub-site mirrors die often: Continue walks on (same quality → other sources → lower) and can take up to a minute. Seek-bar previews only for local files. Release preferences cover MovieBox / hub titles; anime keeps its own provider and audio memory. The TV app needs its own rebuild to get shared changes. Next-episode for MovieBox / hub titles is desktop only (the TV's player has no `wt/nav`).

## YouTube sync, channels, startup (2026-12-15, round 6)
- `watchtracker/yt_sync.py`: follows/subs/tombstones (`gone`) in `youtube.json`, newest change per id wins; travels inside `<dev>.state.json.gz` under `"youtube"` (sync.py). Cross-process lock `youtube.lock`; `YouTube._txn()` wraps every load-modify-save.
- History thumbnails: `artwork.lookup` synthesizes i.ytimg.com picture for `youtube:<id>` keys (index was device-local).
- Subscriptions page = channel strip only (real avatars, square channel thumbnail, fetched lazily, synced). `channel(cid,page)` pages 30 at a time from `UULF<id>` playlist (RSS caps at 15; now only used for "new" counts).
- Startup: mpv launches yt-dlp with `no-js-runtimes` (≈1.5-3 s faster); Lua retry hook re-enables the runtime via `wt-ytjs` script-opt.

## Age-restricted YouTube and starting sooner (2026-12-16)
- `watchweb/yt_signin.py`: a spare account signs in through a throwaway Edge profile; only YouTube cookies are kept (`data/web/youtube-cookies.txt`), used only for videos refused for their age. `ytdlp` skips Node < 22 (no formats when signed in).
- `wt-player/ytdirect.lua`: opens streams from a yt-dlp answer already at hand (quality / audio change, prepared start).
- Prepare-ahead, asked by the title pages: `/youtube/prefetch`, `/video/prepare` (bridge op `prepare`, link held 10 min, used once), `/anime/prepare` (first stream put in front of anime-sh's walk). Failures are silent; Play looks again.
