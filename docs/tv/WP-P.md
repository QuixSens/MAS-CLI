# WP-P: Python portability for the Android TV app

Status: done 2026-11-08. Windows behaviour unchanged (tests below). The POSIX branches are verified
against a fake `/proc` only; real verification happens on the TV (WP-E).

## What changed

| File | Change |
|---|---|
| `src\watchtracker\winproc.py` | POSIX branch for every public name. Windows code paths untouched; `ctypes.wintypes` and `_PMC` are now defined only when `IS_WINDOWS` (they would be a risk to import on Android). |
| `src\watchtracker\paths.py` | `Paths.default()` honours `WATCHTRACKER_ROOT` (root override; data = `root\data` unless `WATCHTRACKER_DATA_DIR`). |
| `src\watchtracker\daemon.py` | `run_in_thread(paths, cfg, stop_event)`, `stop_inprocess()`, `start_detached()` delegates to a thread when `WATCHTRACKER_INPROCESS_DAEMON=1` (idempotent, one thread per process, same file lock/heartbeat/pid file as the detached daemon). `run()` got an optional `stop_event` (loop sleeps on the event, so stop is immediate). `setup_logging` closes the handler it replaces (restart in one process must not leak the file). |
| `src\watchweb\server.py` | `serve(..., signals=True, on_ready=None)`; `idle_exit_s=0` disables the idle exit (the TV app must never exit by itself); `_Server` subclass whose `capture_signals` is a no-op when `signals=False` (uvicorn already skips signals off the main thread; this makes it explicit). `loopback_socket` already only set `SO_EXCLUSIVEADDRUSE` if the constant exists; on Linux it sets nothing, and a plain bind to 127.0.0.1 without `SO_REUSEADDR` is exclusive. |
| `src\watchweb\android_host.py` (new) | `start / stop / status` (contract names as specified). |
| `src\watchweb\moviebox.py` | **line 509-510 (CRLF file)**: `self.exe = exe or paths.root / os.environ.get("WATCHWEB_BRIDGE_EXE", "build/moviebox-bridge/moviebox-bridge.exe")` (an absolute env value wins over `root /`). Nothing else. |
| `src\watchweb\anime.py` | **line 185** `self.available = (env_dir / "anime_sh").is_dir() or os.environ.get("WATCHWEB_ANIME_SH_IMPORTABLE") == "1"`; **line 187** `sys.path.append` additionally requires `(env_dir / "anime_sh").is_dir()`. Nothing else. |
| `android\python-shims\pydantic\__init__.py`, `pydantic_settings\__init__.py` (new) | pydantic subset (below). |
| `android\python-requirements.txt` (new) | pinned list for Chaquopy. |
| `tests\unit\test_android_pydantic_shim.py` (+ `_android_shim_driver.py`), `test_android_posix.py`, `test_android_boot.py` (+ `_android_boot_driver.py`) | 36 new tests. |
| `envs\android-py311\` | venv from `tools\python311` (3.11.18); `extra\anime_sh` is a copy of `envs\anime-sh\anime_sh` (no pydantic/typer/rich/textual/PIL around it). Re-create the copy when anime-sh is updated. |

## winproc POSIX design

* `process_info(pid)`: `/proc/<pid>/stat` (parsed after the *last* `)` - the command name may contain
  spaces and parentheses), start time = `btime` of `/proc/stat` + field 22 / `SC_CLK_TCK` (default 100).
  If `/proc/stat` is unreadable (Android may hide it) the boot time comes from `CLOCK_BOOTTIME`.
  Zombie / dead state = not alive. If `/proc/<pid>` is hidden (other uid, Android 7+ hidepid) it falls back
  to `os.kill(pid, 0)` (EPERM counts as alive, like Windows "access denied"), with `create_ms=None`.
* `image` is always `None` on POSIX, so `mpv_instance_alive` only applies the PID-reuse test
  (`create_ms > started_at_ms + 5000` = a different process). The "executable name starts with mpv" test
  cannot apply: on the TV the player instance *is* the app process (`tvtracker`, `pid = os.getpid()`).
* `FileLock` already had an `fcntl.flock(LOCK_EX|LOCK_NB)` branch and works as is (flock is per open file
  description, so it also excludes a second `FileLock` in the same process - the Windows semantics).
* `ProcessWatch`: tries `os.waitpid(pid, WNOHANG)` first (our own child: real exit code), on
  `ChildProcessError` it watches `/proc` liveness; the start time recorded at construction guards PID reuse.
  Caution: reaping with `waitpid` would steal the exit status from a `subprocess.Popen` object that owns the
  same child - `ProcessWatch` is only meant for processes somebody else started (jobs.py usage).
* `process_usage / self_usage`: `utime+stime` from stat, `VmRSS` / `VmHWM` from status; same keys, `None`s
  when unreadable.

## In-process mode / android_host

`start(files_dir, native_lib_dir, app_version)`:
1. env: `WATCHTRACKER_ROOT=<files>/wt`, `WATCHTRACKER_INPROCESS_DAEMON=1`, `WATCHWEB_PLATFORM=android-tv`,
   `WATCHWEB_BRIDGE_EXE=<native_lib_dir>/libmoviebox_bridge.so`, `TMPDIR=<root>/tmp` (and `tempfile.tempdir`
   reset), `HOME` if unset, `WATCHWEB_ANIME_SH_IMPORTABLE=1` if `anime_sh` is importable. Dirs created.
2. `<root>/web/dist/index.html` must exist (else `FileNotFoundError`); `<root>/config/watchtracker.toml`
   is created from the built-in default if the app did not copy it (`config.py` has no Windows paths; the
   file only holds tracking thresholds, ingest interval, retention, backup count - nothing to adapt).
3. `server.serve(...)` in thread `watchweb-server` (port 47615, fallback to an OS port by `_bind`; no idle
   exit; no signals); waits up to 60 s for `server.started` plus a `/_launcher/ping`, then starts the
   ingester thread. Failure: tail of `logs/web.log` is put in the exception.
4. Idempotent (second `start` returns the same JSON); `stop()` sets `should_exit` (the lifespan shutdown
   stops jobs, anime-sh, the MovieBox bridge, artwork), joins, then `daemon.stop_inprocess()`; start-after-stop
   works in the same process (tested). `status()` never raises.

Not done in Python (belongs to the app): putting `android\python-shims` before site-packages on the
Chaquopy source path; `WATCHWEB_PLATFORM` is only exported (app.py/WP-T reads it).

## pydantic shim

Subset actually used by `anime_sh/config/schema.py` and `loader.py`: `BaseModel` (annotated defaults,
`Field(default, default_factory, ge, gt, le, lt, min_length, max_length)`, nested models from dicts,
`extra` ignore/forbid/allow, lax coercion for str / int / float / bool / list / Optional / dict),
`field_validator` (after/before, stacked on `@classmethod`), `model_fields[...].annotation`,
`model_dump`, `model_validate`, `model_copy`, `ValidationError` (a `ValueError` with `.errors()` loc/type);
`BaseSettings` with `SettingsConfigDict`, `env_prefix`, `env_nested_delimiter`, case-insensitive names,
JSON for complex fields, `settings_customise_sources` ordering with deep merge (env above init).
Unsupported Field kwargs raise `NotImplementedError` instead of being ignored. Equivalence is tested by
loading anime-sh's config in a subprocess with real pydantic and with the shim (16 cases: no file, missing
file, typical TOML, lax numbers, unknown keys, env override incl. nested/JSON/lowercase, ge / gt / several
errors / wrong types / fractional int / non-table section / invalid env, `config set` valid and invalid):
resolved config and (for errors) failing locations + error types are identical.

anime-sh uses pydantic *only* in `config\schema.py` and `loader.py` (plus words in comments of `cli\main.py`
and `__init__.py`; `cli\main.py` calls `cfg.model_dump()` which the shim has).

## Windows-only code inventory (src\watchtracker, src\watchweb)

| Place | What | Android status |
|---|---|---|
| `winproc.py` | ctypes Win32, msvcrt | POSIX branches added |
| `daemon.start_detached` | pythonw + creation flags | guarded by `sys.platform`; bypassed by `WATCHTRACKER_INPROCESS_DAEMON=1` |
| `launch.py:51/61` | `DETACHED_FLAGS` (0 off-NT), mpv exe | unused on the TV (WP-T replaces the player) |
| `launcher.py` (watchweb) | pythonw, winreg (Edge lookup), `os.startfile`, creation flags | desktop launcher only, never imported by `android_host` |
| `audit.py` | `winreg`, `creationflags=0x08000000` | CLI audit command, desktop only |
| `doctor.py:46` | creationflags guarded by `os.name` | POSIX-safe; `doctor` itself checks Windows files |
| `adapters\moviebox.py:339` | `tasklist` | CLI/TUI adapter, unused on the TV |
| `moviebox.py` (watchweb) | `CREATE_NO_WINDOW` guarded by `os.name`; ffmpeg.exe path | safe; ffmpeg features are off on the TV |
| `release_probe.py:20`, `thumbs.py` | `getattr(subprocess, "CREATE_NO_WINDOW", 0)` | 0 on POSIX; thumbs need ffmpeg (off) |
| `app.py:157` | `vendor\ffmpeg\ffmpeg.exe` default | file absent on the TV: Inspect/frames disabled (WP-T/U) |
| `ingest._absolute_path` | `ntpath` | only for `kind == "file"` locators; TV items are URLs. If WP-T ever spools a POSIX file path it would be rewritten with backslashes |
| `app.py:747` | UNC test `p.startswith("\\\\")` | local media listing, off on the TV |
| `server.py` | `SO_EXCLUSIVEADDRUSE` | already `hasattr`-guarded |
| `paths.py` | `mpv.exe`, `python.exe`, `pythonw.exe`, `moviebox-tui.exe` properties | pure path strings, never touched on the TV |
| named pipes (`\\.\pipe`) | only in tests (`tests\helpers.py`) and mpv IPC (`jobs.py`, `anime.py` `_ObservedPlayer`) | player is replaced by WP-T |
| `os.kill(pid, 0)` | the old POSIX fallback in `process_info` is now only used when `/proc/<pid>` is hidden | NOTE: on Windows `os.kill(pid, 0)` terminates the process - it is never reached on Windows (the Windows branch is separate), and the new tests mock it |

## Verification

Windows, `vendor\python` 3.13:
* `.\Test-WatchTracker.ps1 -Only unit`: **130 passed, 0 failed** (94 existing + 36 new).
* `unittest tests.web.test_web_security tests.web.test_web_api tests.web.test_web_server` (scratch
  `WATCHTRACKER_DATA_DIR` via `tests\web\common.py`): **24 run, 23 passed, 1 failed** - the known
  `test_web_server.test_start_bind_single_instance_stop` (`psutil` returns no listening sockets on this
  machine; the server started, wrote `web.json` and printed the launch link before that assertion).
  test_web_anime / test_web_video / playback suites were not run, as instructed.

Python 3.11.18 (`envs\android-py311`, `--require-hashes` for `config\web-requirements.txt`, the five extra
anime-sh dependencies from `android\python-requirements.txt`, shims first on `sys.path`):
* `from anime_sh.cli.container import build_container` works; `user_db`, `cache_db`, `metadata`, `playback`,
  `library_service` build; after that `typer, rich, textual, PIL, colorama` are **not** in `sys.modules`.
* `tests\unit\test_android_boot.py` (driver `_android_boot_driver.py`, scratch files dir, OS-chosen port):
  `android_host.start()` returned in 0.23-0.34 s with `{port, launcher_secret, root}`;
  `GET /` 200 text/html; `POST /_launcher/token` 200 with the secret / 403 with a wrong one;
  `GET /launch?t=` 303 -> `/` with a session cookie; `GET /api/v1/session` 200 `{"ok": true, "version": "0.1.0"}`
  (401 without cookie); `GET /api/v1/anime/status` 200 `{"available": true, "catalog": true}`;
  `status()` shows the ingester running with a fresh heartbeat; second `start` returns the same port;
  `stop()` closes the port, removes `web.json` / `daemon.pid`, leaves no ingester thread; restart in the
  same process works. Process memory ~40 MB RSS on Windows.

Not verifiable on Windows (to do on the TV): the real `/proc` parsing and `SC_CLK_TCK`, whether Android
12 lets the app read `/proc/stat` and its own `/proc/self/*` (own uid: yes in practice), `fcntl.flock` on
the app files dir, Chaquopy's `ssl` / certifi CA lookup for `httpx`, running the bridge executable from
`nativeLibraryDir`, uvicorn thread behaviour under Chaquopy's threading, 32-bit memory use.

## Requirements (`android\python-requirements.txt`)

Web: anyio 4.15.1, click 8.5.0, h11 0.16.0, idna 3.20, starlette 1.9.0, typing-extensions 4.16.0, uvicorn 0.54.0.
anime-sh runtime: httpx 0.28.1, httpcore 1.0.9, certifi 2026.10.19, aiosqlite 0.22.1, platformdirs 4.12.1.
**All pure Python (`py3-none-any`): no native code, nothing to flag.** Optional / not installed:
typer, rich, textual, textual-image, pillow (CLI/TUI only; `build_container` and the website never import
them - verified), curl-cffi (lazy import with httpx fallback; no Chaquopy wheel). Pillow, if ever wanted, has
Chaquopy cp311 armeabi-v7a wheels (use the Chaquopy repo version).

## Open risks

1. `certifi` data file: Chaquopy must extract `certifi` (`extractPackages("certifi")` in Gradle) or
   httpx's `certifi.where()` points into the APK; verify HTTPS from the TV first.
2. The shim must shadow any real pydantic; on Chaquopy there is none, but keep `pydantic*` out of requirements.
3. `ProcessWatch` + `waitpid` can reap a child owned by a `Popen` (documented above).
4. `/proc/<pid>` of other apps is hidden on Android 7+: PID-reuse protection degrades to liveness for foreign
   processes (the tracker's own pid is always readable).
5. `server.setup_logging` still replaces its handlers without closing the old ones (leaks one file handle per
   restart in one process; the Android app starts once).
6. `envs\android-py311\extra\anime_sh` is a copy, not a link; refresh with anime-sh updates.
7. Windows firewall / security: no change; `SO_EXCLUSIVEADDRUSE` kept on Windows.
