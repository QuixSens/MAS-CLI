# All-in-One-Nuvio: feasibility audit (2026-10-26)

Repository evaluated: https://github.com/NuvioPlugin/All-in-One-Nuvio — `main` at `3f09a6f` (2026-10-02), `dev` at `cd14572` (2026-10-02).
Nothing in the application was changed. Raw probe data: `docs\nuvio\evidence\`.

Evidence labels used throughout:

- **[V]** verified by a test I ran on 2026-10-26 (listed in section G0).
- **[S]** established by reading source code (file and line given).
- **[A]** assumption or inference, not verified.

Testing boundary (your rule: "limit extraction and playback testing to authorized sources and content"): the sites that matter here (MoviesDrive, HindMoviez, HDHub4u, 4KHDHub, MovieBox) are unlicensed distribution sites, so I held to **catalog/listing searches and release metadata only**. I resolved no hoster links, fetched no media bytes and played nothing. Upstream JavaScript was **not executed**. "Advertised" quality therefore means what a listing title or the MovieBox API claims, not anything verified from a stream.

---

## A. Executive verdict

**Conditionally worthwhile, and only in a much narrower form than "integrate All-in-One-Nuvio".** Do not integrate the repository, its runtime or its modules. At most, port **one** provider (MoviesDrive) into the existing Rust provider layer, and do that only if a wider evidence round confirms the gain and you decide the source is acceptable to use.

Why:

1. **The gap is different from what we assumed.** 4KHDHub carries essentially no Bollywood films: 0 of 20 Hindi titles. Control searches work: Oppenheimer, Dune: Part Two and Thunderbolts* are found, while Dangal, Pathaan, RRR, Jawan and Kalki are not [V]. MovieBox, which you already have, has 19/20 of the same titles in its catalog and streams for 18/20. But **9 of those 18 top out at 480p–720p** [V]. The real problem is *quality on older/catalog Hindi titles*, plus a few holes.
2. **What the repository adds for that gap is small.** Two sources it scrapes, MoviesDrive and HindMoviez, list 12/20 and 11/20 of the test titles. Over MovieBox they would improve **6 of 20** titles: one title MovieBox can't stream (Masaan), four advertised upgrades from ≤720p to 1080p (3 Idiots, K3G, The Lunchbox, Chhichhore), and one advertised 4K (Chhaava). All of that is *advertised*, not verified [V]. The weakest titles stay weak everywhere: Sholay, Andaz Apna Apna, Sardar Udham, Jaane Bhi Do Yaaro, Vikram Vedha 2017 and Pyaasa.
3. **Genuine Hindi 4K is rare.** Only 1 of 20 Hindi titles has a valid 4K listing anywhere (Chhaava, labelled "DS4K", which usually means a 1080p encode *downscaled* from a 4K source) [V].
4. **The code is not reusable as code.** About 50 of the 66 modules on `main` are deliberately obfuscated (javascript-obfuscator `_0x…` identifiers, hundreds to 41 000 per file) [S]. The runtime is Nuvio's Hermes engine with non-standard features (`cfKiller` fetch option, `SCRAPER_SETTINGS`) [S]. Modules hard-code third-party TMDB API keys and fetch a remote domain list from someone else's GitHub at runtime [S]. Several invent quality labels or fall back to the *first search hit* when no title matches [S].
5. **What *is* reusable is knowledge.** MoviesDrive (and HDHub4u) use the same HubCloud/HubDrive/Pixeldrain file-host chain that your Rust 4KHDHub resolver already handles, safely (`apps\MovieBox-Tui\src\providers\fourkhdhub\hubcloud.rs`) [S]. A MoviesDrive provider in Rust needs a new search/parse layer, roughly 300–500 lines modelled on `fourkhdhub\client.rs` + `parser.rs`. Everything after that (bridge, website, mpv, tracker) already exists.
6. **Maintenance cost is high for any scraper here.** The repository is 5 months old, has deleted about 30 provider files in that time, and its hard-coded domains are already stale against its own domain list (4khdhub `.click`→`.one`, hdhub4u `new6`→`new9`, moviesdrive `.christmas`→`.beer`) [V/S]. HDHub4u's search backend answered HTTP 522 on all 20 queries during the test [V].

---

## B. Existing architecture audit

Verified against the code, not only the README. Baseline on 2026-10-26: unit 82, integration 16, web 136 passed.

| Capability | Where it lives | Notes for this audit |
|---|---|---|
| Playback observer | `src\mpv\portable_config\scripts\watchtracker.lua` | Reads identity from `--script-opts` `moviebox-provider/subject_id/season/episode` (lines 316–329) or a base64 `watchtracker-identity`. **Any new provider launched through MovieBox's `player::command` gets tracked with no Lua change.** |
| Spool → SQLite | `src\watchtracker\ingest.py`, `db.py`, `migrations\0001–0003` | Single writer, idempotent. Untouched by any option below. |
| Identity | `src\watchtracker\identity.py` `resolve_moviebox` (line 207) | Key `moviebox:<provider>:<subject>[:s<S>e<E>]`; provider is a free string, so `moviebox:moviesdrive:/path/` works as is [S]. Adds `media_external_id` `moviebox:<provider>`. |
| Canonical films | `src\watchtracker\works.py` | `work` table with `imdb_id`/`tmdb_id`/`wikidata_id` filled from Wikidata without any API key. Groups copies across providers at read time. Has one 4KHDHub-specific rule (series year, line 117). |
| 4KHDHub | `apps\MovieBox-Tui\src\providers\fourkhdhub\` (client 488, hubcloud 580, parser 629 lines) | Search on the site, release parsing, HubCloud/HubDrive/GreenMotors/Pixeldrain resolution, **SSRF guard** (`validate_playback_url`: https only, no private IPs, line 316), mirror scoring. Base URL `https://4khdhub.one/`. |
| Provider abstraction | `apps\MovieBox-Tui\src\providers\mod.rs`, `models.rs` | Traits `Provider` (search, details) and `ReleaseProvider` (episode_streams). `Release` carries quality, codec, language, size, mirrors with headers. MovieBox-TUI also has `addons` (Stremio protocol, not enabled), `dramachi`, `bdix`. |
| Website ↔ providers | `src\moviebox-bridge\src\main.rs` (JSON lines on stdio) supervised by `src\watchweb\moviebox.py` | **This is the extension point.** Provider allowlist in `arg_provider` (bridge) and `PROVIDERS`/`_SUBJECT` (Python). Per-call timeouts (25/35/20 s), crash/restart budget, opaque release ids: **the browser never sees a URL**. Logs go to `logs\moviebox-bridge.log`, never to the protocol pipe. |
| Release picker | `web\src\pages\Video.tsx` (lines 336–350), `moviebox.py` `choose_release` | Shows quality, size, codec, language, mirror count; user picks. Auto-pick prefers ≤1080p and puts CAM last. |
| mpv launch | bridge `launch()` → `moviebox_tui::player::command` | Passes headers, subtitle file, resume `--start`, DASH sidecar. Detached; tracked by the Lua script. |

Technical debt relevant here:

- Provider ids are stringly typed in three places: the bridge `arg_provider`, Python `PROVIDERS`/`_SUBJECT`, and TS `VideoProvider` in `web\src\api.ts:378`. Adding a provider touches all three, which is small but easy to miss.
- No quality *verification* exists. Resolution is whatever the provider reports. The earlier fix round found 4KHDHub labelling everything 2160p (docs\TEST-RESULTS.md).
- MovieBox "resolution" values are also unverified metadata [A].

---

## C. Repository assessment

**Shape [S].** `manifest.json` lists 66 scrapers. Each is one CommonJS file in `providers\` exporting `getStreams(tmdbId, mediaType, season, episode)` → `[{name, title, url, quality, headers?, subtitles?, behaviorHints?}]` (contract: `dev:DOCUMENTATION.md` "The Provider API"). The input is a **TMDB id**; each module looks up title and year on TMDB itself and then searches the site by title.

**Runtime [S].** Nuvio's Hermes engine (`dev:DOCUMENTATION.md` §Architecture). Globals: `fetch`, `console`, `setTimeout`, `URL`. Allowed `require`s: `cheerio-without-node-native`, `crypto-js`, `aes-js` (`dev:package.json`). Non-standard features: a `cfKiller: true` fetch option, presumably Cloudflare handling inside Nuvio, used by hindmoviez, animepahe, anichi and cinemacity (`dev:src\hindmoviez\http.js`); `globalThis.SCRAPER_SETTINGS`. One module (`vixsrc.js`, 1 MB) bundles Node built-ins (`http2`, `tls`, `net`) and only runs under Node.

**Source availability [S].**

- `main`: about 50 of 66 modules are obfuscated with javascript-obfuscator, including every Hindi-focused one except hdhub4u and moviesdrive (hindmoviez, movies4u, zinkmovies, vegamovies, desiflix, einthusan, moonflix, cinefreak, movieblast, xpass, playimdb, 1shows, goated, movieshunt, …). `src\`, `build.js` and `package.json` are gitignored on `main`.
- `dev` has readable `src\` for about 24 providers (including hdhub4u, hindmoviez, moviesdrive), a `build.js` (esbuild, `minify: false`) and a GPL-3.0 `LICENSE`. A GitHub Action (`dev:scripts\sync_dev_plugins_to_main.py`) copies built files to `main`. The obfuscated `main` files from other contributors (README credits about 10 authors) have **no source anywhere in the repository**.

**Per-module behaviour (readable ones) [S]:**

| Module | Search | Matching | Quality | Notable |
|---|---|---|---|---|
| `4khdhub.js` | `/?s=<title year>` HTML | Levenshtein < 5 on the English TMDB title, year ±1 | Height from HTML; **any "4K" in the item HTML → 2160** (line ~263) | Duplicates your Rust provider; no SSRF checks; no seekability ranking |
| `hdhub4u.js` | Typesense JSON at `search.hdhub4u.glass` | Jaccard + year score > 0.3, **else `searchResults[0]`** (line 801) | **Unknown → 1080** (line 480) | HubCloud chain like 4KHDHub; BuzzServer/HubCdn/StreamTape/Pixeldrain extractors |
| `moviesdrive.js` | `/search.php?q=<imdb id>` then `q=<title>` (Typesense-shaped JSON with `imdb_id`) | IMDb id equality, else title substring, **else `hits[0]`** (line 332) | From page text | HubCloud + GDFlix + Pixeldrain |
| `dev:src\hindmoviez` | `/?s=<title>` HTML (`cfKiller`) | Substring + year | **Unknown → 720** | `gdshine.org` API chain with a signing step (`signHShare`) |

All of them fetch `https://raw.githubusercontent.com/phisher98/TVVVV/refs/heads/main/domains.json` at runtime (`4khdhub.js:43`, `dev:src\hindmoviez\http.js`). That third-party file decides which hosts the code contacts.

**Licensing [S/V].**

- README says GPL-3.0 but `main` has **no LICENSE file**. `dev` has the GPL-3.0 text and `package.json` says `"GPL-3.0"`.
- The obfuscated modules have no source, and GPL-3.0 requires the "preferred form for modification". Their real license and authorship are **unresolved**: they cannot be redistributed with confidence.
- MovieBox-TUI is `MIT OR Apache-2.0`. Translating GPL code line by line into it would make the patched build GPL on distribution. Reimplementing behaviour (endpoints, selectors, decode steps are functional facts) does not. Since the project is kept local, GPL obligations only bite if you share the build [A, not legal advice].
- Dependencies [V, npm registry]: `cheerio-without-node-native` (MIT; the 0.20.x line used is 2016-era; the latest version is flagged deprecated "critical bug"); `crypto-js` 4.2 (MIT; maintainer states "no longer maintained").
- Embedded TMDB API keys (`4khdhub.js:41`, `dev:src\*\constants.js`) belong to third parties. Using them breaches TMDB's per-registrant key terms. Your app has no TMDB key configured (`config\metadata.toml`) and gets TMDB ids from Wikidata instead.

**Churn [V, git history].** First commit 2026-05-24. Hindi-relevant files were changed 1–9 times each. About 30 provider files were deleted in 5 months (bollyflix, hdmovie2, movieboxhindi, isaidub, …). Most `main` commits are the sync bot.

---

## D. Provider comparison

Coverage probe on 20 Hindi(-dubbed) films, 2026-10-26 [V]. ✓ = matching listing (title and year ±1); resolution = highest *advertised*. MovieBox and 4KHDHub went through your real `moviebox-bridge.exe` (`search`, `releases` metadata).

| # | Title | MovieBox (existing) | 4KHDHub (existing) | MoviesDrive | HindMoviez | Better than MovieBox? |
|---|---|---|---|---|---|---|
| 1 | Maharaj (2024) | 1080 | ✗ | ✓ 1080 ¹ | error | – |
| 2 | Vikram Vedha (2022) | 1080 | ✗ | ✓ 1080 | ✗ | – |
| 3 | Vikram Vedha (2017, Tamil) | 720 | ✗ | ✗ | ✗ | – |
| 4 | Maharaja (2024, Tamil) | 1080 | ✗ | ✓ 1080 | ✓ 1080 | – |
| 5 | Dangal (2016) | 1080 | ✗ | ✓ 1080 BluRay | ✓ 1080 | – |
| 6 | 3 Idiots (2009) | **480** | ✗ | ✗ | ✓ 1080 | **yes** |
| 7 | Sholay (1975) | 480 | ✗ | ✗ | ✗ | – |
| 8 | Pyaasa (1957) | ✗ | ✗ | ✗ | ✗ | – |
| 9 | Jaane Bhi Do Yaaro (1983) | 720 | ✗ | ✗ | ✗ | – |
| 10 | Andaz Apna Apna (1994) | 480 | ✗ | ✗ | ✗ | – |
| 11 | Kabhi Khushi Kabhie Gham (2001) | **480** | ✗ | ✗ | ✓ 1080 | **yes** |
| 12 | Gangs of Wasseypur (2012) | 1080 | ✗ | ✓ 1080 (Part 1 and 2 separate) | ✓ 720 | – |
| 13 | The Lunchbox (2013) | **720** | ✗ | ✓ 1080 BluRay | ✓ 1080 | **yes** |
| 14 | Masaan (2015) | **no streams** ² | ✗ | ✓ 1080 | ✓ 1080 | **yes** |
| 15 | Tumbbad (2018) | 1080 | ✗ | ✓ 1080 | ✓ 1080 | – |
| 16 | Chhichhore (2019) | **480** | ✗ | ✓ 1080 | ✓ 1080 | **yes** |
| 17 | Sardar Udham (2021) | 480 | ✗ | ✗ | ✗ | – |
| 18 | Laapataa Ladies (2024) | 1080 | ✗ | ✓ 1080 ³ | ✗ | – |
| 19 | Stree 2 (2024) | 1080 | ✗ | ✓ ³ | ✓ 1080 | – |
| 20 | Chhaava (2025) | 1080 | ✗ | ✓ "DS4K … 4K" ³ | ✓ 1080 | advertised 4K |
| | **Totals** | catalog 19, streams 18, ≥1080p: 9 | **0** | **12** | **11** (+1 error) | **6** |

¹ Found by title; the site's own post carries a wrong IMDb id (`tt4501268`). ² MovieBox: "No stream sources available". ³ Found only after I corrected my own wrong IMDb ids (see G0); the first pass returned *other films* for these ids.

Other modules, by evidence class:

| Provider | Hindi relevance | Status | Overlap | Integration | Main risk |
|---|---|---|---|---|---|
| MoviesDrive | High (12/20) | Search works [V]; extraction untested | Partly overlaps MovieBox; 4KHDHub-family hosts | **Moderate**: reuse Rust HubCloud resolver | Domain churn; `hits[0]` fallback must not be copied |
| HindMoviez | High (11/20) | Search works without `cfKiller` [V]; extraction untested | Same | Harder: new `gdshine` chain with signing | Signing scheme changes; obfuscated on `main` |
| HDHub4u | Probably high [A] | **Search API HTTP 522 on 20/20** [V] | HubCloud chain | Moderate (same resolver) | Search backend down; default-1080 labelling |
| UHDMovies | Low for Hindi films (0/20 [V]); Hindi *dubs* of Hollywood (controls found) | Search works [V] | Overlaps 4KHDHub (4K Hollywood) | Moderate | Not a Hindi-film source |
| 4KHDHub (`4khdhub.js`) | 0/20 [V] | – | **Duplicate**; your Rust version is stricter | – | None worth taking |
| MovieBox (`moviebox.js`) | Same API as yours | – | **Duplicate** | – | – |
| movies4u, zinkmovies, vegamovies, cinefreak, einthusan, desiflix, moonflix, xpass, playimdb, 1shows, movieshunt | Claimed Hindi | Homepage reachable [V]; code **obfuscated**, untested | Unknown | Cannot audit or port | Unknown behaviour |
| goated, allmovieland, ctgmovies, fibwatch | Claimed Hindi | Homepage **failed** (522 / TLS errors) [V] | – | – | Down |
| movieblast, gramcinema | Claimed Hindi | Redirect to **/login** [V] | – | Out of scope: account/cookie gated | Auth bypass not allowed |
| Anime modules (animekai, hianime, animepahe, …) | n/a | – | anime-sh already owns anime | – | TMDB-id identity would collide with AniList episode numbering |
| vidsrc, vidlink, videasy, vidfast, … | English embeds | Untested | – | Encrypted/obfuscated | High churn |
| torrentio | – | – | – | Different class (torrents/debrid) | Not this project's model |

---

## E. Integration options

| Option | What it means | Reuse | Packaging | Maintenance | Verdict |
|---|---|---|---|---|---|
| **1. Node sidecar running the Nuvio modules** | Bundle node.exe + npm deps; a JSON-lines wrapper calls `getStreams(tmdbId, …)` | High *in theory*: any module | +30 MB Node runtime; deprecated deps; obfuscated code executed with full user rights; `cfKiller` missing, so modules silently degrade | Pull upstream changes blindly | **Reject**: unauditable code, third-party API keys, remote domain list, invented quality labels, no SSRF guard, stdout logging fights a stdio protocol |
| **2. Copy selected readable JS into a Node sidecar** | Same as 1, only hdhub4u/moviesdrive/hindmoviez from `dev` | Low–moderate | Same Node cost for two or three scrapers | You own JS forks of upstream | Reject: pays the runtime cost for little |
| **3. MovieBox-TUI `addons` provider (Stremio protocol)** | Point the existing addon client at some Stremio addon | Existing code | None | – | Not applicable: Nuvio modules are not Stremio addons (`dev:server.js` only serves files) |
| **4. Port one provider into the Rust provider layer** *(recommended)* | New `providers\moviesdrive\` in the MovieBox-TUI patch, implementing `Provider` + `ReleaseProvider`, reusing `fourkhdhub::hubcloud` | Upstream *knowledge* (endpoints, selectors, flow); your own resolver code | **None new**: same bridge exe, same `Build-MovieBoxBridge.ps1 --locked`, no new crates expected (reqwest, scraper, serde already locked) [A] | One site's search/page markup; resolver shared with 4KHDHub | **Best value for least complexity** |
| 5. Do nothing new; tune MovieBox | Ensure every MovieBox Hindi variant (`[Hindi]` subject vs original) is offered; show "best available" | – | – | – | Worth doing anyway (small), but doesn't fix the 480p catalog titles |

---

## F. Proposed end-to-end design (option 4)

1. **Search.** Video page → provider tab "MoviesDrive" (TS `VideoProvider` gets `"moviesdrive"`). The bridge `search` op calls `MoviesDriveClient::search(q)` → `GET {base}/search.php?q=<q>&page=1`. Results become `CatalogItem`s with id = site path (like 4KHDHub), title, year and, new, the post's `imdb_id` kept as metadata. **No first-hit fallback**: only items that pass title+year matching are returned for automatic linking. Plain search lists everything, as today.
2. **Title page.** `details` parses the post page (poster, year, seasons when it is a series). `/api/v1/video/register` links it to a `work` through the existing `works.sync`. If the post's `imdb_id` equals `work.imdb_id` (from Wikidata), that is an **explicit provider-id mapping** (`media_external_id` `moviebox:moviesdrive` → path, plus IMDb) instead of a title guess. A mismatch is treated as no-match, because the site's ids are sometimes wrong (Maharaj case).
3. **Sources.** `releases` parses the post's quality blocks (h5 links) into `Release`s: quality, size, codec and audio language taken from the block text, mirrors = HubCloud/HubDrive/GDFlix/Pixeldrain links. The page shows them in the existing picker. Quality is shown as **"advertised"** until verified (step 5).
4. **Play.** `play` → `resolve_release` → `fourkhdhub::hubcloud::resolve` / `resolve_hubdrive` (made `pub(crate)`), with mirror scoring that prefers seekable hosts and `validate_playback_url` (SSRF guard). GDFlix is reported as "unsupported mirror" in the first version. mpv starts through `player::command` with `moviebox-provider=moviesdrive`, so **the Lua tracker, ingest, resume and history work unchanged**. Resume comes from `resume_target` of `moviebox:moviesdrive:<path>`. Film-level resume across copies already works through `works` (the `_film_resume` logic).
5. **Quality verification (separate phase).** On selection, an optional preflight runs `vendor ffprobe` against the resolved URL with the release's headers (10 s timeout, first bytes only). It records width/height/codec/bitrate as "verified" next to the release. `choose_release` ranks by verified, then advertised.
6. **Failure isolation.** Already structural: each op has a timeout in the bridge; one provider erroring returns `unavailable`/`timeout` for that call only. Provider domains are pinned in MovieBox config (as `fourkhdhub` is), never fetched from a third-party list; a domain change is a config edit you make.
7. **Security.** The browser still sends only opaque ids. Subjects are validated by a regex like 4KHDHub's path regex. No URL ever comes from the page. Logs stay in `logs\`.

Anime is untouched: anime-sh and AniList identities never pass through this path.

---

## G. Validation plan

**G0. Tests already run (2026-10-26)**

- Regression baseline, full `Test-WatchTracker.ps1` run at 20:50: **unit 82, integration 16, web 136 passed, 0 failed** (`tests\results\summary.txt`).
- Coverage probe: `evidence\results.json` (20 titles × 6 sources, with every request's status and latency) and `evidence\moviebox_releases.json`.
- **Error in my own test data, corrected:** 6 of my 20 hand-entered IMDb ids were wrong. Wikidata cross-check flagged them, e.g. "Laapataa Ladies" → Godzilla Minus One, "Stree 2" → Shaitaan, "Chhaava" → Hanu Man. With wrong ids, MoviesDrive's IMDb search confidently returned those wrong films. I re-ran those titles with Wikidata-verified ids; table D uses the corrected results. **Implication for the design: id-based lookups must take ids from `work` (Wikidata) and never from hand input or the site, and must cross-check title and year.**
- 4KHDHub controls: Oppenheimer, Dune: Part Two, Thunderbolts* found; Dangal, Pathaan, RRR, Jawan, Kalki not found.
- Reachability of about 24 provider hosts (homepage GET only).

**G1. Acceptance tests for an implementation**

| Area | Test | Pass criterion |
|---|---|---|
| Coverage | Fixed eval set: these 20 plus about 20 of your own wanted titles; run on 3 different days | MoviesDrive adds ≥1 *playable* source for ≥25 % of titles where MovieBox has none or <1080p |
| Matching | Top automatic match per title, checked by hand, including alias titles (Lost Ladies, K3G, Chhava) | 0 wrong films; ambiguous → no auto-match |
| Extraction | `releases` → `play` resolve per title | ≥80 % resolve; median time-to-releases ≤10 s, p95 ≤25 s |
| Quality | ffprobe width/height vs advertised | Report the mismatch rate; "4K" only shown verified |
| Playback | mpv starts, 120 s without stall, seek to 50 % | Start ≤15 s; seek works on preferred mirror |
| Tracking | Existing integration patterns on a fake MoviesDrive catalog (`MOVIEBOX_BRIDGE_TEST_CATALOG`) | Resume within ±2 s; viewing time excludes pauses and seeks; coverage and completion per TRACKING-MODEL.md; two different releases of one film map to one `media` row; grouped with the MovieBox copy in one `work` |
| Isolation | Fake MoviesDrive returning 522 / hanging | MovieBox and 4KHDHub calls unaffected; bridge restart budget not consumed |
| Security | Existing hubcloud SSRF tests plus subject regex fuzz | Private-IP or http playback URLs rejected; `..`/host injection rejected |
| Portability | Offline `Build-MovieBoxBridge.ps1` (`--locked`) | No new runtime, no new global install, no new crate unless justified |
| Regression | `Test-WatchTracker.ps1` (unit, integration, web) + `cargo test` in the MovieBox-TUI checkout | Same pass count as the baseline |

---

## H. Implementation roadmap

Each phase is accepted or rejected on its own evidence; none starts without your go-ahead.

| Phase | Work | Reuses | Accept if | Reject/stop if |
|---|---|---|---|---|
| 1. Evidence round (no app code) | Your decision on whether these sources are acceptable to use. Eval set grows to about 40 titles (your list). Listing probe on 3 days. If you approve, a resolve + ffprobe check on a handful of titles to *verify* advertised quality. | `scratchpad` probe scripts | MoviesDrive gives verified ≥1080p where MovieBox doesn't on ≥25 % of the set | Gain < 10 %, or most "1080p" are not 1080p |
| 2. MoviesDrive provider (Rust, offline) | `providers\moviesdrive\{mod,client,parser}.rs`; HTML/JSON fixture tests; `hubcloud` made shared; patch file regenerated | upstream `moviesdrive.js` *flow* (not code); your `fourkhdhub\hubcloud.rs` | `cargo test` green; fixtures cover movie, series, missing-quality, wrong-imdb post | – |
| 3. Bridge + website wiring | Allowlist in bridge, `PROVIDERS`/`_SUBJECT`, TS type + label; fake-catalog web tests | existing bridge/test catalog | Full suite equal to baseline + new tests | Any tracker or schema change becomes necessary (it shouldn't) |
| 4. Quality verification | ffprobe preflight, "advertised/verified" badges, `choose_release` ranking | `vendor` ffmpeg (already used by `thumbs.py`) | Mismatch rate visible; no added latency unless asked | – |
| 5. Optional: cross-source panel | On a film page with `imdb_id`, ask MovieBox + MoviesDrive in parallel (2 calls, bounded) and list combined releases | `works`, existing release picker | p95 ≤ 25 s; 0 wrong-film results | – |
| 6. Optional: HindMoviez | Only if phase 1 shows it covers titles MoviesDrive doesn't (3 Idiots, K3G in this sample) | `dev:src\hindmoviez` flow | Same criteria as phase 2 | Signing scheme proves unstable |

---

## I. Final recommendation

**Smallest change likely to help:** phases 1–3 for **MoviesDrive only**, as a Rust provider in the existing MovieBox-TUI patch, behind the existing bridge, website picker, mpv launch and tracker. In this sample that is the one source that improves several Hindi titles over MovieBox while reusing your existing, hardened HubCloud resolver. Add phase 4 (verified quality) before trusting any "4K" label.

**Not worth integrating:**

- The Nuvio runtime, a Node sidecar, or any module run as-is.
- All obfuscated modules (about 50): unauditable, no source, unclear license.
- `4khdhub.js` and `moviebox.js`: duplicates of what you already have, and weaker.
- Every anime module: anime-sh owns anime, and TMDB-id identity would collide with AniList.
- Embed aggregators (vidsrc/vidlink/videasy/…), torrentio, and account-gated providers (MovieBlast, GramCinema).
- UHDMovies *for Hindi films* (0/20). It only has Hindi dubs of Hollywood films, which 4KHDHub largely covers.
- HDHub4u **for now**: its search API was down for the whole test. It uses the same HubCloud chain, so revisit cheaply if it recovers.

**Not solved by any of this:** pre-1995 classics and some catalog titles (Sholay, Pyaasa, Andaz Apna Apna, Sardar Udham) are ≤720p or absent on every source tested.

**Open questions / evidence still needed**

- Whether advertised 1080p/4K on MoviesDrive is real: needs the phase-1 verification, which needs your decision on authorization.
- MovieBox's own "resolution" values are also unverified.
- `D3adlyRocket/Hindi-Nuvio` (a companion "All Hindi" repo linked from the README) was **not evaluated**.
- Legal: these are unlicensed distribution sites, like the 4KHDHub and MovieBox sources the project already uses. Whether to add another is your decision, not a technical one.
