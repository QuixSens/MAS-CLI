"""ytdlp - keeps the YouTube extractor (yt-dlp) current without ever disturbing what is playing.

YouTube changes something every few weeks and a yt-dlp that worked yesterday stops resolving videos. So,
unlike every other download of this project (pinned by Setup, config/dependencies.json), yt-dlp updates
itself, from its own GitHub releases:

  * once every 24 hours (`maybe_check`, from the tracker's loop), and at once when a YouTube video fails to
    resolve or play (`report_failure`; at most every FAILURE_RECHECK_S, so a broken video cannot loop);
  * the download is checked against the release's SHA2-256SUMS before it is kept, then it must run
    (`--version` has to name the release) before it is used;
  * every version has a folder of its own (tools/yt-dlp/<version>/). A new one is switched to by rewriting
    one small state file (atomically), so a player that is running keeps the program it started with and
    nothing is ever replaced while in use. The version before stays, for rollback;
  * a version that fails twice in a row after it was switched to, while the one before had worked, is
    rolled back and not taken again (`bad`) until a newer release comes;
  * when nothing was downloaded yet, or every managed version is unusable, the copy Setup installed
    (vendor/mpv/yt-dlp.exe) is used.

On Windows the release's yt-dlp.exe is used; elsewhere (the Android app) its zipapp `yt-dlp`, pure Python.
Nothing here imports yt-dlp; callers run `program()` (or, in-process on Android, put `zipapp()` on sys.path).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from .paths import Paths
from .winproc import FileLock

log = logging.getLogger("watchtracker.ytdlp")

REPO = "yt-dlp/yt-dlp"
CHECK_EVERY_S = 24 * 3600
FAILURE_RECHECK_S = 30 * 60          # a failing video asks for a check at most this often
FAILURES_TO_ROLL_BACK = 2
RETRY_OFFLINE_S = 3600
DOWNLOAD_TIMEOUT_S = 120
SMOKE_TIMEOUT_S = 60
USER_AGENT = "matinee-updater"       # generic: GitHub wants a User-Agent, never personal details
IS_WINDOWS = sys.platform == "win32"
ASSET = "yt-dlp.exe" if IS_WINDOWS else "yt-dlp"
# YouTube's player challenges need a JavaScript engine. Measured 2026-12-15 on this PC, resolving one video:
# Node 3 s, QuickJS 13 s (yt-dlp itself starts in 1 s). So Deno, yt-dlp's recommended engine, is fetched once
# (44 MB, pinned to the digest GitHub publishes); an engine already on the computer is used instead; QuickJS
# (2 MB) only when neither is there. Engines change rarely: they are not updated automatically.
DENO = {"version": "v2.9.9", "asset": "deno-x86_64-pc-windows-msvc.zip",
        "sha256": "efdeb5d780faba02b4af2dddaaae6b360c188f97f0e43774df56e0240b7aeade"}
QUICKJS = {"version": "v0.18.0", "asset": "qjs-windows-x86_64.exe",
           "sha256": "ff03398d74ea6e6bd3a8e58058f7003225abcac229d7d57775b7aaae812a49c7"}
_VERSION = re.compile(r"^\d{4}\.\d{2}\.\d{2}(?:\.\d+)?$")

_busy = threading.Lock()             # one check at a time in this process (the file lock covers other processes)


# ---------------------------------------------------------------------------------------------- state
def home(paths: Paths) -> Path:
    return paths.root / "tools" / "yt-dlp"


def _state_file(paths: Paths) -> Path:
    return home(paths) / "state.json"


def load_state(paths: Paths) -> dict:
    try:
        st = json.loads(_state_file(paths).read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(paths: Paths, st: dict) -> None:
    f = _state_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")      # one per writer
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, f)                       # readers see the old state or the new one, never half of it


def baseline(paths: Paths) -> Path | None:
    """What Setup installed (pinned, never changed here); in the Android app, the archive the app was built with."""
    p = paths.root / "vendor" / "mpv" / "yt-dlp.exe" if IS_WINDOWS else paths.root / "vendor" / "yt-dlp" / "yt-dlp"
    return p if p.is_file() else None


def fetch_archive(paths: Paths, version: str | None = None) -> Path:
    """The pure-Python yt-dlp (the release's `yt-dlp` zipapp) of `version` (default: the one in use here), checked
    against the release's SHA-256 list. For the Android build, which ships it as the app's own copy."""
    version = version or program(paths)[1]
    if version == "pinned" or not _VERSION.match(version):
        version = latest_version()
    target = home(paths) / version / "yt-dlp"
    try:
        want = expected_sha256(version, "yt-dlp")
    except OSError:
        if target.is_file():                 # checked when it was downloaded; it only got its name by passing
            return target
        raise
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == want:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name("yt-dlp.partial")
    got = _download(f"https://github.com/{REPO}/releases/download/{version}/yt-dlp", part)
    if got != want:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"yt-dlp {version} archive: checksum mismatch ({got}, expected {want})")
    os.replace(part, target)
    return target


# ---------------------------------------------------------------------------------------------- in-process
# The Android app cannot start a second Python: yt-dlp is imported from its archive instead. The first import in a
# process stays (an update is used from the next start of the app).
_lib: tuple | None = None
_lib_lock = threading.Lock()


def library(paths: Paths):
    """(yt_dlp module, its version)."""
    global _lib
    with _lib_lock:
        if _lib is None:
            path, version = program(paths)
            if path is None:
                raise FileNotFoundError("no yt-dlp")
            if path.suffix.lower() == ".exe":
                raise RuntimeError("yt-dlp here is a program, not an archive")
            sys.path.insert(0, str(path))
            import yt_dlp                                                  # noqa: PLC0415 - from the archive above
            _lib = (yt_dlp, version)
        return _lib


class Failed(Exception):
    """yt-dlp ran and said no (the text is yt-dlp's)."""


def extract(paths: Paths, argv: list[str]) -> tuple[dict, str]:
    """`yt-dlp -J <argv>` in this process: (the info dict, the version that answered)."""
    yd, version = library(paths)
    po = yd.parse_options(argv)
    # ignoreerrors: the command line's default would have a refused video answer None instead of saying why.
    opts = {**po.ydl_opts, "quiet": True, "no_warnings": True, "noprogress": True, "simulate": True, "ignoreerrors": False}
    with yd.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(po.urls[0], download=False)
        except yd.utils.DownloadError as e:
            raise Failed(str(e)) from None
        if info is None:
            raise Failed("ERROR: no answer for this address")
        return ydl.sanitize_info(info), version


def _entry_path(paths: Paths, e: dict | None) -> Path | None:
    if not e or not _VERSION.match(str(e.get("version", ""))):
        return None
    p = home(paths) / e["version"] / ASSET
    return p if p.is_file() else None


def program(paths: Paths) -> tuple[Path | None, str]:
    """The yt-dlp to run now and its version ("pinned" for Setup's copy)."""
    st = load_state(paths)
    for e in (st.get("current"), st.get("previous")):
        p = _entry_path(paths, e)
        if p is not None and e["version"] not in st.get("bad", []):
            return p, e["version"]
    b = baseline(paths)
    return b, "pinned"


def command(paths: Paths) -> list[str] | None:
    """argv prefix that runs the current yt-dlp (the zipapp needs a Python)."""
    p, _ = program(paths)
    if p is None:
        return None
    return [str(p)] if p.suffix.lower() == ".exe" else [sys.executable, str(p)]


# ---------------------------------------------------------------------------------------------- network
def _get(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:            # noqa: S310 - fixed https hosts
        return r.read()


def latest_version() -> str:
    """The newest stable release's tag. The API first; its 60-an-hour limit is far away at one a day,
    but a shared address can hit it, so the /latest redirect is the fallback."""
    try:
        tag = json.loads(_get(f"https://api.github.com/repos/{REPO}/releases/latest"))["tag_name"]
    except Exception:  # noqa: BLE001
        req = urllib.request.Request(f"https://github.com/{REPO}/releases/latest", method="HEAD",
                                     headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r:             # noqa: S310
            tag = r.geturl().rstrip("/").rsplit("/", 1)[-1]
    if not _VERSION.match(tag or ""):
        raise ValueError(f"unexpected release tag {tag!r}")
    return tag


def expected_sha256(version: str, asset: str = ASSET) -> str:
    sums = _get(f"https://github.com/{REPO}/releases/download/{version}/SHA2-256SUMS").decode("utf-8", "replace")
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == asset and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    raise ValueError(f"{asset} is not in the checksums of {version}")


def _download(url: str, dest: Path) -> str:
    """Streams to `dest`; returns its SHA256."""
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as r, open(dest, "wb") as out:   # noqa: S310
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            h.update(chunk)
            out.write(chunk)
    return h.hexdigest()


def _runs(path: Path, version: str) -> bool:
    """The new program must start and name its own release. The zipapp (Android) is read, not started: the app's
    Python cannot run a second interpreter, and the archive's own version file says the same."""
    if path.suffix.lower() != ".exe":
        import zipfile
        try:
            with zipfile.ZipFile(path) as z:
                text = z.read("yt_dlp/version.py").decode("utf-8", "replace")
            return re.search(r"__version__\s*=\s*['\"]([^'\"]+)", text).group(1) == version
        except (OSError, KeyError, AttributeError, zipfile.BadZipFile) as e:
            log.warning("yt-dlp %s is not a usable archive: %s", version, e)
            return False
    argv = [str(path)] if path.suffix.lower() == ".exe" else [sys.executable, str(path)]
    try:
        flags = 0x08000000 if IS_WINDOWS else 0                       # CREATE_NO_WINDOW
        out = subprocess.run(argv + ["--version", "--ignore-config", "--no-update"], capture_output=True,
                             text=True, timeout=SMOKE_TIMEOUT_S, creationflags=flags)
        return out.returncode == 0 and out.stdout.strip() == version
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("yt-dlp %s does not start: %s", version, e)
        return False


# ---------------------------------------------------------------------------------------------- update
def check(paths: Paths, reason: str = "daily") -> str:
    """Looks for a newer yt-dlp and installs it. Returns what happened (for logs and tests); never raises."""
    if not _busy.acquire(blocking=False):
        return "busy"
    lock = FileLock(str(home(paths) / ".lock"))
    try:
        home(paths).mkdir(parents=True, exist_ok=True)
        if not lock.acquire():
            return "busy"                     # the website and the tracker share the folder
        st = load_state(paths)
        st["checked_at"] = time.time()
        if reason == "failure":
            st["failure_checked_at"] = st["checked_at"]
        _save_state(paths, st)
        try:
            version = latest_version()
        except Exception as e:  # noqa: BLE001 - offline: try again in an hour, not tomorrow
            log.info("yt-dlp update check (%s) failed: %s", reason, e)
            st["checked_at"] = time.time() - CHECK_EVERY_S + RETRY_OFFLINE_S
            _save_state(paths, st)
            return "offline"
        ensure_js_runtime(paths)
        cur = (st.get("current") or {}).get("version")
        if version == cur or version in st.get("bad", []):    # bad: rolled back from it; waits for a newer one
            return "current"
        result = _install(paths, version)
        if result != "installed":
            return result
        st = load_state(paths)
        prev = st.get("current")
        st["previous"] = prev if prev and _entry_path(paths, prev) else st.get("previous")
        st["current"] = {"version": version, "sha256": _sha_of(paths, version), "installed_at": time.time(),
                         "failures": 0, "worked": False}
        _save_state(paths, st)
        log.info("yt-dlp %s installed (%s); %s kept for rollback", version, reason,
                 (st.get("previous") or {}).get("version") or "the pinned copy")
        _prune(paths, st)
        return "installed"
    except Exception:  # noqa: BLE001 - an update must never break the app
        log.exception("yt-dlp update failed")
        return "error"
    finally:
        lock.release()
        _busy.release()


def _sha_of(paths: Paths, version: str) -> str:
    h = hashlib.sha256()
    with open(home(paths) / version / ASSET, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _install(paths: Paths, version: str) -> str:
    want = expected_sha256(version)
    stage = home(paths) / f".{version}.partial"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    try:
        got = _download(f"https://github.com/{REPO}/releases/download/{version}/{ASSET}", stage / ASSET)
        if got != want:
            log.warning("yt-dlp %s: checksum mismatch (%s, expected %s); not installed", version, got, want)
            return "checksum"
        if not _runs(stage / ASSET, version):
            log.warning("yt-dlp %s does not run here; not installed", version)
            return "broken"
        final = home(paths) / version
        if final.exists():
            shutil.rmtree(final, ignore_errors=True)
        os.replace(stage, final)
        return "installed"
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _prune(paths: Paths, st: dict) -> None:
    """Only the current and the previous version stay. One still running (a player started with it) is locked
    on Windows: it stays until a later check."""
    keep = {(st.get("current") or {}).get("version"), (st.get("previous") or {}).get("version")}
    for d in home(paths).iterdir():
        if d.is_dir() and _VERSION.match(d.name) and d.name not in keep:
            try:
                shutil.rmtree(d)
            except OSError:
                log.debug("yt-dlp %s still in use; removed later", d.name)


def due(paths: Paths, now: float | None = None) -> bool:
    st = load_state(paths)
    return (now or time.time()) - float(st.get("checked_at") or 0) >= CHECK_EVERY_S


def maybe_check(paths: Paths) -> bool:
    """The 24-hour check, in the background. True if one was started."""
    if not due(paths):
        return False
    if not IS_WINDOWS and not home(paths).exists():
        return False                         # the phone fetches yt-dlp only once YouTube has been used there
    threading.Thread(target=check, args=(paths, "daily"), name="ytdlp-update", daemon=True).start()
    return True


# ---------------------------------------------------------------------------------------------- outcomes
_report_lock = threading.Lock()        # listings run side by side: one read-modify-write of the state at a time


def report_success(paths: Paths, version: str) -> None:
    """A YouTube video resolved and played with `version`."""
    if version == "pinned":
        return
    with _report_lock:
        _report_success(paths, version)


def _report_success(paths: Paths, version: str) -> None:
    st = load_state(paths)
    cur = st.get("current") or {}
    for e in (cur, st.get("previous") or {}):
        if e.get("version") == version and (not e.get("worked") or e.get("failures")):
            e["worked"], e["failures"] = True, 0
            _save_state(paths, st)
            return


def report_failure(paths: Paths, version: str, why: str = "") -> str:
    """A YouTube video did not resolve or play with `version`. Rolls back when this version keeps failing and the
    one before worked, and looks for a fix (newer release) in the background. Returns "rolled_back" or "checking"
    or "waiting" (a check ran less than FAILURE_RECHECK_S ago)."""
    with _report_lock:
        return _report_failure(paths, version, why)


def _report_failure(paths: Paths, version: str, why: str) -> str:
    st = load_state(paths)
    cur, prev = st.get("current") or {}, st.get("previous") or {}
    outcome = "waiting"
    if version == cur.get("version"):
        cur["failures"] = int(cur.get("failures") or 0) + 1
        if (cur["failures"] >= FAILURES_TO_ROLL_BACK and not cur.get("worked") and prev.get("worked")
                and _entry_path(paths, prev) is not None):
            st.setdefault("bad", []).append(cur["version"])
            st["bad"] = st["bad"][-10:]
            st["current"], st["previous"] = prev, cur
            outcome = "rolled_back"
            log.warning("yt-dlp %s keeps failing (%s); back to %s", cur["version"], why, prev["version"])
        _save_state(paths, st)
    if time.time() - float(st.get("failure_checked_at") or 0) >= FAILURE_RECHECK_S:
        threading.Thread(target=check, args=(paths, "failure"), name="ytdlp-update", daemon=True).start()
        if outcome != "rolled_back":
            outcome = "checking"
    return outcome


def rollback(paths: Paths) -> bool:
    """By hand (CLI / settings): the version before becomes current again."""
    st = load_state(paths)
    prev = st.get("previous")
    if _entry_path(paths, prev) is None:
        return False
    cur = st.get("current")
    if cur:
        st.setdefault("bad", []).append(cur["version"])
    st["current"], st["previous"] = prev, cur
    _save_state(paths, st)
    return True


NODE_OLDEST = 22                     # yt-dlp refuses an older Node ("unsupported"): a signed-in video then has no formats
_node_ok: dict[str, bool] = {}


def _which(name: str) -> str | None:
    """An engine on the computer that yt-dlp accepts."""
    found = shutil.which(name)
    if not found or name != "node":
        return found
    if found not in _node_ok:
        try:
            out = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=10,
                                 creationflags=0x08000000 if IS_WINDOWS else 0).stdout
            _node_ok[found] = int(out.strip().lstrip("v").split(".")[0]) >= NODE_OLDEST
        except (OSError, ValueError, subprocess.SubprocessError):
            _node_ok[found] = False
    return found if _node_ok[found] else None


def js_runtime(paths: Paths) -> str | None:
    """yt-dlp's --js-runtimes value. WATCHTRACKER_JS_RUNTIME ("deno", "node:C:\\path\\node.exe") wins; then the
    fetched Deno; then Deno or Node already on the computer; then the fetched QuickJS (slow, but works)."""
    env = os.environ.get("WATCHTRACKER_JS_RUNTIME")
    if env:
        return env
    d = _deno_path(paths)
    if d.is_file():
        return f"deno:{d}"
    for name in ("deno", "node"):
        found = _which(name)
        if found:
            return f"{name}:{found}"
    q = _quickjs_path(paths)
    return f"quickjs:{q}" if q.is_file() else None


def _deno_path(paths: Paths) -> Path:
    return home(paths) / "deno" / DENO["version"] / ("deno.exe" if IS_WINDOWS else "deno")


def _quickjs_path(paths: Paths) -> Path:
    return home(paths) / "quickjs" / QUICKJS["version"] / ("qjs.exe" if IS_WINDOWS else "qjs")


def _fetch_pinned(paths: Paths, spec: dict, repo: str, target: Path, *, unzip: str | None = None) -> bool:
    """One pinned engine file: downloaded beside its place, checked, then moved there in one step."""
    stage = target.parent.with_name(target.parent.name + ".partial")
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    try:
        url = f"https://github.com/{repo}/releases/download/{spec['version']}/{spec['asset']}"
        got = _download(url, stage / spec["asset"])
        if got != spec["sha256"]:
            log.warning("%s: checksum mismatch (%s); not installed", spec["asset"], got)
            return False
        if unzip:
            import zipfile
            with zipfile.ZipFile(stage / spec["asset"]) as z:
                with z.open(unzip) as src, open(stage / target.name, "wb") as out:
                    shutil.copyfileobj(src, out)
            (stage / spec["asset"]).unlink()
        elif spec["asset"] != target.name:
            os.replace(stage / spec["asset"], stage / target.name)
        target.parent.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage, target.parent)
        log.info("%s %s installed for yt-dlp", target.stem, spec["version"])
        return True
    except Exception as e:  # noqa: BLE001
        log.info("%s not fetched: %s", spec["asset"], e)
        return False
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def ensure_js_runtime(paths: Paths) -> bool:
    """Windows: Deno once, unless an engine is already on the computer (the phone gets its own with the app).
    QuickJS is fetched only when Deno cannot be. True when yt-dlp has an engine."""
    if not IS_WINDOWS or os.environ.get("WATCHTRACKER_JS_RUNTIME"):
        return js_runtime(paths) is not None
    if _deno_path(paths).is_file() or _which("deno") or _which("node"):
        return True
    if _fetch_pinned(paths, DENO, "denoland/deno", _deno_path(paths), unzip="deno.exe"):
        return True
    return _quickjs_path(paths).is_file() or _fetch_pinned(paths, QUICKJS, "quickjs-ng/quickjs", _quickjs_path(paths))


def mpv_args(paths: Paths, js: bool = True) -> list[str]:
    """For an mpv that opens a YouTube address: this yt-dlp (mpv.conf's ytdl-raw-options stay) and the engine.
    Given on the command line, so a player that is already running is never affected by a later switch."""
    p, _ = program(paths)
    out = [f"--script-opts-append=ytdl_hook-ytdl_path={p}"] if p is not None else []
    rt = js_runtime(paths)
    if rt and js:
        out.append(f"--ytdl-raw-options-append=js-runtimes={rt}")
    elif rt:
        # Without the engine yt-dlp uses the clients that need none (all qualities, full speed: measured), 1.5-3 s
        # sooner than with it. The player asks again with the engine if a video does not open (wt-ytjs).
        out += ["--ytdl-raw-options-append=no-js-runtimes=", f"--script-opts-append=wt-ytjs={rt}"]
    return out


def status(paths: Paths) -> dict:
    st = load_state(paths)
    path, version = program(paths)
    return {"version": version, "path": str(path) if path else None, "checked_at": st.get("checked_at"),
            "current": st.get("current"), "previous": st.get("previous"), "bad": st.get("bad", [])}


__all__ = ["check", "maybe_check", "due", "program", "command", "report_success", "report_failure", "rollback",
           "status", "home", "load_state", "mpv_args", "js_runtime"]
