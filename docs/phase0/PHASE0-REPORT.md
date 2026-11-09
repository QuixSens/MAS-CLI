# Phase 0 report: technical spikes for the local web application

Date: 2026-10-21. Code: `spikes\phase0\` (kept; see its README). Raw results:
`docs\phase0\evidence\`. Every spike ran against scratch state
(`WATCHTRACKER_DATA_DIR` / `WATCHTRACKER_SPOOL_DIR`, scratch app homes); the real
`data\watch.db`, `anime.db` and `history.json` were verified untouched afterwards
(0 sessions or player instances in the spike window, store mtimes before the
spikes).

Verdict: **GO**, approved by the user on 2026-10-21 with conditions (Edge residue,
evidence preservation, dependency policy).

## Spike 1 - MovieBox bridge (live)

`spikes\phase0\moviebox-bridge` (~330 lines Rust; path dependency on
`apps\MovieBox-Tui`; lockfile identical to upstream's plus the crate). Built
offline with `tools\rust` + `tools\llvm-mingw`.

| Check | Result |
|---|---|
| Search / details / releases | live, 1.2-3.4 s (10.6 s cold) |
| Movie session A | `moviebox:moviebox:2413592258760133680`, 0 -> 31.4 s, quit, 33 checkpoints, max gap 1.009 s |
| Movie session B (resume) | started at 31.0 s (canonical resume), same media record |
| TV episode | `...:8022479500279775376:s1e1`, episode under a `series` parent |
| MovieBox's own history (`HistoryManager::new`) | one entry per title, 31 s / 44 s / 26 s |
| Duplicates | import 0; `imported_progress` 0 |
| Stale MovieBox value | not imported; canonical written back through MovieBox's inbox |
| 4KHDHub | HubCloud -> R2, playing in 4.6-7.7 s, `moviebox:fourkhdhub:/the-odyssey-...-7480/` |

Not covered: DASH sidecar, the interactive TUI screen, TUI + web concurrently.

## Spike 2 - anime-sh in-process in Starlette (live)

`spikes\phase0\web\spike_server.py`; venv `spikes\phase0\.venv` (starlette 1.9.0,
uvicorn 0.54.0, click 8.5.0, psutil 7.2.2; sees `envs\anime-sh` via a `.pth`).

| Check | Result |
|---|---|
| Security envelope | no cookie 401; bad/rebinding Host 421; wrong/reused token 403; POST without/foreign Origin or without X-WT 403; form body 415; cookie HttpOnly + SameSite=Strict |
| Session A (ep 1) | `anilist:154587:e1`, intro skip 0 -> 96 s, played to 127.4 s |
| Session B | anime-sh's own anime.db made stale (5 s, 1 h old); scoped write-back fixed it; started at 127 s |
| Session C (ep 2) | `anilist:154587:e2`, same series parent |
| Events | 44 SSE events, resolving -> launching -> playing -> progress -> player_exit -> done |
| Duplicates / cleanup | import 0; all mpv exited, container closed, daemon stopped, server exit 0 |

Found and fixed: SSE kept uvicorn's graceful shutdown waiting; the venv
`python.exe` is a launcher (the interpreter has another pid). Not covered:
de-obfuscating proxy, auto-next, completion, concurrent jobs.

## Spike 3 - containment (revised dependency policy)

System Node 20.20.1 / npm 10.8.2 (already installed); 69 packages into the
project's `node_modules`; `tsc` + Vite 7.3.7 build 2.1 s. Method: full snapshots
(profile, ProgramData, Windows\Temp, D:\ except the project: 1.41 M entries; all
HKCU keys) per window, an idle control window, and an open-file sampler of the
process tree (no admin, so no ProcMon/ETW).

| Window | Application-owned writes outside the project | Tool / browser / OS writes |
|---|---|---|
| npm install + build | none | `%LOCALAPPDATA%\npm-cache` (150 MB + 2 debug logs) |
| server + Edge + anime playback | none | GPU driver shader caches; shell window/jump-list bookkeeping; Edge items below |
| MovieBox bridge playback | none | GPU driver caches |

Edge: `--profile-directory=WatchTracker` (own MAC key), `TMP`/`TEMP` inside the
project (its temp downloads stay inside), and `WM_CLOSE` to the app window (whole
tree exits in 0.6 s; `taskkill` without /F does not work). Unavoidable:
`identity_helper.exe` touches Windows account caches (Edge implicit sign-in).
`--inprivate` does not prevent it and is not used. **Correction (Phase 1
audit):** the user's own Edge profile (`Profile 5`) was opened at the moments
an Edge app window was *closed normally* (WM_CLOSE), with or without
`--inprivate`; forced kills did not do it - see `EDGE-REGISTRY-RESIDUE.md`.

Inside the project but outside `spikes\`: `.pyc` in `cache\pycache`, wheels in
`cache\pip`, five `.pyc` in `vendor\python` (venv creation / pip list), and
`tools\cargo-home\.global-cache` (cargo's usage tracker, updated by the offline
build). No application file changed.

## Carried into Phase 1

Edge launch flags above; graceful SSE shutdown; track the real interpreter pid;
start the daemon normally (never `--no-idle-exit`); subject ids never in URL
paths; npm keeps its default shared cache.
