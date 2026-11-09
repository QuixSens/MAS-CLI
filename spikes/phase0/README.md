# Phase 0 spikes (throwaway)

Prototypes that answer the three Phase 0 questions before any website work.
Nothing here is product code, and nothing outside this folder was changed to
make it work. Every run uses scratch state under `state\`; the real
`data\watch.db`, `data\apps\anime-sh` and `data\apps\moviebox` are never opened
for writing.

## Contents

| Path | What |
|---|---|
| `moviebox-bridge\` | Rust crate: MovieBox-TUI's library (path dependency on `apps\MovieBox-Tui`) behind a JSON-lines stdio protocol. `Cargo.lock` = upstream's lock plus this crate |
| `build-bridge.ps1` | Builds it with the project toolchain (`tools\rust`, `tools\llvm-mingw`, offline from `tools\cargo-home`) into `moviebox-bridge\target` and `bin\` |
| `spike1_moviebox.py` | Spike 1: live movie (two sessions + resume) and TV episode via the bridge; checks watch.db, MovieBox's own history, import/stale-progress rules |
| `spike1b_fourkhdhub.py` | Spike 1b: the 4KHDHub path (HubCloud resolution) |
| `web\spike_server.py` | Spike 2/3: Starlette server hosting anime-sh in-process, loopback security envelope, SSE job events, static frontend |
| `spike2_anime.py` | Spike 2: three consecutive live anime sessions through the server |
| `frontend\` | Spike 3: minimal React + TypeScript + Vite build (toolchain probe only, not the UI) |
| `spike3_browser.py`, `spike3_edge_close.py` | Spike 3: Edge `--app` with a project-local profile; close behaviour |
| `containment\` | `snap.py` (filesystem + HKCU snapshot/diff), `proctrace.py` (process tree + open files), `analyze.py`, `detail.py`, `show.py` |
| `spikelib.py` | Shared test helpers |
| `.venv\` | Spike-only venv (bundled Python). Own packages: starlette, uvicorn, click, psutil. Sees `envs\anime-sh` through `masclip_anime_sh_env.pth` |
| `state\` | Every run's scratch state, logs and results (`*\results.json`, `*.jsonl`) |

## Rerun

```powershell
.\spikes\phase0\build-bridge.ps1
vendor\python\python.exe -s -E spikes\phase0\spike1_moviebox.py
vendor\python\python.exe -s -E spikes\phase0\spike1b_fourkhdhub.py
spikes\phase0\.venv\Scripts\python.exe spikes\phase0\spike2_anime.py
cd spikes\phase0\frontend; npm install; npm run build; cd ..\..\..
spikes\phase0\.venv\Scripts\python.exe spikes\phase0\spike3_browser.py [--mitigated] [--no-play]
spikes\phase0\.venv\Scripts\python.exe spikes\phase0\spike3_edge_close.py
```

Live tests open muted mpv windows and an Edge app window.

## Remove

```powershell
Remove-Item -Recurse -Force .\spikes\phase0
```

Outside this folder the spikes left only: compiled `.pyc` files in
`cache\pycache` and downloaded wheels in `cache\pip` (both rebuildable caches);
npm's own cache in `%LOCALAPPDATA%\npm-cache`; Edge's registry key
`HKCU\Software\Microsoft\Edge\PreferenceMACs\WatchTracker` (from the mitigated
runs; delete it with `reg delete "HKCU\Software\Microsoft\Edge\PreferenceMACs\WatchTracker" /f`
if wanted). See the Phase 0 report for the full audit.
