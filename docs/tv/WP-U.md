# WP-U: TV layout for the website (web\)

Status: done 2026-11-08. Scope: `web\**`, `tests\web\tv_nav_check.py`, this file. No backend change.

## What changed

New files (all TV-only, scoped under `html.tv`):

| File | Purpose |
|---|---|
| `web\src\tv\tv.ts` | Activation (contract C5): UA contains `WatchTrackerTV/`, or `?tv=1` (remembered in `localStorage["wt.tv"]`, `?tv=0` forgets), or `GET /api/v1/session` says `platform == "android-tv"` (late: the app remounts in TV layout). `useFeature("local" / "downloads" / "inspect")` (contract C4, every field optional): always true on the desktop; on the TV the session's `features` decide; a desktop browser emulating the TV with `?tv=1` has no session proof, so those features are off there too. |
| `web\src\tv\nav.ts` | Spatial navigation, focus memory and recovery (below). |
| `web\src\tv\tv.css` | TV layout and focus styling. |
| `web\src\tv\tv-type.css` | GENERATED type scale (`web\tools\gen-tv-type.py` reads `styles.css`, writes a larger-`font-size` twin of every px font-size rule under `html.tv`). |

Edits to existing files (each is a no-op on the desktop): `main.tsx` (TV shell: top bar instead of sidebar, a `#/search` page, remount when the session says TV, `Local` page replaced by a notice when the feature is off), `components\Shell.tsx` (`TvNav`, `Search` gets a `page` variant: inline results, never closes), `components\Bits.tsx` (rails are not tab stops on the TV; D-pad scrolls them), `components\Media.tsx` (icon-only Remove / Mark watched / Start over buttons get text labels on the TV), `pages\Video.tsx` (Download and Inspect hidden unless the feature is on; no autofocus on the search field), `pages\Anime.tsx` (no autofocus), `pages\Library.tsx` (sessions table: three secondary columns tagged `col-optional`, hidden only on the TV), `hooks.tsx` (exports `entryTag`, the history-entry id the app already used for scroll restore). Desktop CSS (`styles.css`) is untouched.

### Layout
Top bar (sticky, opaque, with the Now Playing bar under it instead of floating over content): Home, Movies & Series, Anime, Continue, Watchlist, History, Stats, Search, Settings (Local appears only if `features.local`). Content has 48 px / 27 px overscan margins, body 18 px, smallest text 15 px, buttons 44-48 px, 4 landscape or 6 poster cards per row at 960 px, film page single column, long page descriptions hidden, History rows stacked (title, progress, text buttons). Toasts sit at the bottom, non-interactive. Backdrop blur, shimmer and equalizer animations are off; only transform/opacity transitions remain.

Not shown on the TV: Local Media, Download, Inspect, scroll arrows, Ctrl K hint, trailer and Letterboxd embeds, links that open a new window (`target=_blank`: not focusable; the WebView cannot open them).

### Hover-only UI made reachable
Card play discs (`.play-hover`) appear on `:focus-within`; the card title link and the disc are separate stops. Title-attribute-only labels were the icon-only buttons (now text on the TV). Remaining `title` tooltips only add detail to text that is already visible (age-rating guide, "also on" etc.).

## How spatial navigation works (`nav.ts`)
* One capture-phase `keydown` listener on `window`, installed only in TV mode. Keys: arrows (also `Unidentified` + keyCode 37-40), Enter / `Accept` / `Select` / DPAD_CENTER (keyCode 23), Back (`Escape`, `BrowserBack`, `GoBack`, `XF86Back`, keyCode 4), media Play/Pause keys (click the focused card's play disc, else the page's primary hero button), PageUp/PageDown.
* Candidates: `a[href]`, buttons, inputs, selects, textareas, summaries and `[tabindex>=0]` that are visible (`checkVisibility`), not `target=_blank`, not in toasts. An open `<dialog>` restricts the scope to itself (focus trap).
* One `getBoundingClientRect` pass per key press over the candidates. Left/right need vertical overlap; score = distance along the axis + alignment penalty, and a candidate in the same group (rail, grid, button row, bar, `.segmented`...) beats one outside it. Up/down: strictly-below elements scored by gap + horizontal overlap/centre offset (partly-overlapping ones only as fallback). Nothing that way: the page scrolls to read on, but never so far that the focused element leaves the screen.
* After a move: rails/scrollers scroll horizontally to keep the element 24 px inside; the page scrolls (smooth) to centre the element when it is outside the band between the bar and 40 px above the bottom.
* Enter: `click()` (prevented default, auto-repeat ignored); text fields keep Enter (OK opens Android's keyboard); `<select>` calls `showPicker()`. Arrows inside a text field move the caret and leave only at the start/end (up/down always leave an input).
* Focus recovery: a MutationObserver / `focusout` watchdog puts focus back when it is on `<body>` or on a removed element (after a list reload, a row removal, a dialog closing): the candidate nearest to where focus was. A dialog closing returns to its opener (native behaviour); if the opener is gone, the nearest control.
* Per-route memory: when OK is pressed the focused element's signature (tag, href, label, text) and index are stored under the current history entry id (`entryTag`); on Back/Forward the element is looked up again as soon as the page has rendered it (up to 3 s; after 0.7 s a provisional focus avoids sitting without one). New pages focus their first control; navigating from the top bar keeps focus on the bar (press Down to enter).
* Back: closes a dialog by pressing Cancel, else `history.back()`.

Focus indicator: white 3 px outline + 7 px soft halo, 1.06 scale (buttons, chips, episodes, nav items; cards scale the artwork), rows light up with `:focus-within`, text fields ring the whole box, release rows ring the row. All rules use `:focus`, not `:focus-visible` (programmatic focus on a TV has no pointer history).

## Tests
`tests\web\tv_nav_check.py` (see its docstring). TV run: `vendor\python\python.exe -s -E tests\web\tv_nav_check.py --out <dir>`; desktop screenshots `--desktop <dir> [--dist <dir>]`; pixel diff `--compare A B`. It seeds a scratch tracker under `tmp\tests\tvnav-*` (never `data\`), runs the real WebApp on a free port (not 47615) with anime-sh's real container on the offline fakes (`tests\web\anime_fakes.py`) and the real MovieBox bridge on the offline catalog (`video_fakes.py`: Night Harbor, Lantern Street with 2 episodes and releases), drives headless Edge over CDP (stdlib websocket) at 960x540, deviceScaleFactor 2, real `Input.dispatchKeyEvent` presses and `Input.insertText`.

Invariants checked after every key press: focus never on `<body>`; focused element fully inside the viewport and below the bar; every arrow moves focus or scrolls unless an independent oracle finds nothing focusable that way; a focus ring/highlight exists; no horizontal page scroll; no uncaught page errors; smallest on-screen text >= 14.5 px. Scenario checks: Enter on a card navigates and `history.back()` restores focus to the same card; Enter on episodes and release rows selects them; Download/Inspect/Local absent; a field keeps the caret on Left/Right and Down leaves it; dialog traps focus, Cancel and Escape close it and focus returns to the opener; confirming a removal reloads the list without losing focus; `html.tv` and `wt.tv` set by `?tv=1`.

Scenes: nav bar (all nine items reachable, Enter), Home (hero, rails, card -> Back), Discover (provider/type filters, typing a query, results, title page, episode, release pick, season and subtitle selects, Play button), Anime (discover, show page, Sub/Dub, source select, episodes), History (Remove dialog cancel/Escape/confirm, Sessions view), Search page (typing, results, open), Continue, Watchlist (add by typing), Stats, Settings.

### Results (final run, `docs\tv\shots\` has the key screenshots)
See the "Run log" at the end of this file.

Desktop no-change check: 14 desktop pages at 1366x768 (home, continue, history, history sessions, stats, watchlist, local, settings, discover, anime, anime show, media, library-search dropdown, Remove dialog) screenshotted before and after with the same seeded data and a frozen `Date`, compared with Pillow: 12 identical, `history.png` differs by 1 pixel, `settings.png` differs only in the run-specific port / pid / scratch folder text.

## Known gaps
* Real WebView not tested (no TV in this package): the Android-specific behaviours are by construction: DPAD_CENTER reaching JS as `Enter`/keyCode 23, the native `<select>` picker via `showPicker()`, the IME opening on OK in a field. Headless Edge cannot show a native select popup, so Enter on a select was only checked for `showPicker` being available; reachability of the selects was verified.
* Play was never pressed (it would start mpv / the player). The Play/Pause media key calls the same click.
* `Statistics` bar rows and the film page (needs network metadata) were only checked at layout level offline; film page cast/ratings sections were not exercised with data. Synopsis text beyond the focused control can be read only by scrolling while a control stays on screen.
* Episode grids of long anime (hundreds of buttons) are reached row by row; PageUp/PageDown scroll but do not move focus.
* No spatial-nav unit tests beyond the E2E run; the `target=_blank` links (trailers, "where to watch") are not reachable by design.
* The late session switch (`platform: "android-tv"` arriving after load) remounts the app once; with the UA marker the class is set before first render.

## Run log
Final TV run (`--out tmp\tvwork\tv6`, build of 2026-11-08): **300 key presses, 42 screenshots, 0 failures**; all invariants above passed in every scene; smallest on-screen text 15 px. Report: `docs\tv\shots\wpu-report.json`. Key screenshots (1920x1080): `docs\tv\shots\wpu-004-home-landing.png`, `wpu-006-home-card-focused.png`, `wpu-012-discover-title-landing.png`, `wpu-015-discover-release-focused.png`, `wpu-021-anime-show.png`, `wpu-024-history-landing.png`, `wpu-026-history-dialog.png`, `wpu-031-search-results.png`. Full set: `tmp\tvwork\tv6\`. Desktop before/after: `tmp\tvwork\desk-before`, `desk-after`.
Bugs the harness found and fixed on the way: `overflow-x` on both `html` and `body` made `<body>` the scroller (no page scroll); the focus memory read the focused element after React had swapped the page (now captured when OK is pressed); down-scrolling to read left the focused control off screen (now bounded).
