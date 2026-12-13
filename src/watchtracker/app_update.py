"""New versions of the phone app, without USB.

The PC puts the finished APK into the same hidden Drive folder the history sync uses (`app-phone-<code>.apk`, then
`app-phone.json`, which names it), and the phone looks there. Nobody else can see that folder, and Android installs an
APK over the app only when it is signed with the same key (data\\android\\phone.keystore, scripts\\Build-AndroidTV.ps1).

    python -m watchtracker.app_update publish <apk> <phone|tv> <version code> <version name>
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import threading
import time
from pathlib import Path

from . import sync_drive
from .sync import SyncError

log = logging.getLogger("watchtracker.update")

MAX_APK_BYTES = 300 << 20
CHECK_EVERY_S = 6 * 3600.0
CHECK_AGAIN_S = 600.0               # after a check that failed
_NAME = re.compile(r"app-(phone|tv)-(\d+)\.apk")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def publish(drive, apk: Path, kind: str, code: int, name: str) -> dict:
    """Upload the APK, then say that it is there, then remove the older ones. Interrupted anywhere, the phone
    still finds a complete version."""
    if kind not in ("phone", "tv") or code < 1:
        raise ValueError("kind is phone or tv, and the version code a positive number")
    there = drive.list()
    manifest = f"app-{kind}.json"
    if manifest in there:
        old = json.loads(drive.read(manifest)).get("code", 0)
        if old >= code:
            raise SyncError(f"version {old} is already published; {code} is not newer", "refused")
    info = {"code": code, "name": name, "file": f"app-{kind}-{code}.apk", "size": apk.stat().st_size,
            "sha256": _sha256(apk), "at": int(time.time() * 1000)}
    drive.send_file(info["file"], apk, "application/vnd.android.package-archive")
    drive.write(manifest, json.dumps(info).encode())
    for other in there:
        m = _NAME.fullmatch(other)
        if m and m.group(1) == kind and other != info["file"]:
            try:
                drive.delete(other)
            except SyncError as e:
                log.warning("the old %s stays in the Drive folder: %s", other, e)
    return info


class Updater:
    """The installed app's side: look, download, hand the file to Android (MainActivity.installUpdate)."""

    def __init__(self, paths, kind: str, code: int, name: str, drive=None):
        self.paths, self.kind, self.code, self.name = paths, kind, code, name
        self.file = paths.root / "cache" / "update" / "WatchTracker.apk"
        self._drive = drive
        self._lock = threading.Lock()
        self._drive_open = None
        self._next = 0.0
        self._latest: dict | None = None
        self.state, self.error, self.done = "none", None, 0         # none | checking | available | downloading | ready

    def _open(self):
        if self._drive is not None:
            return self._drive
        acc = sync_drive.account(self.paths)
        if acc is None:
            raise SyncError("turn sync on first: updates come through the same private folder", "not_connected")
        return sync_drive.Drive(acc)                  # its own: the sync thread uses another one at the same time

    def status(self) -> dict:
        new = self._latest
        return {"name": self.name, "code": self.code, "state": self.state, "error": self.error, "done": self.done,
                "latest": {k: new[k] for k in ("name", "code", "size", "at")} if new else None}

    def poll(self) -> dict:
        """What the page asks for: the state, and now and then a look for a new version beside it."""
        if time.monotonic() >= self._next and (self._drive is not None or sync_drive.connected(self.paths)):
            self._start("checking", self._check)
        return self.status()

    def check(self) -> dict:
        self._start("checking", self._check)
        return self.status()

    def download(self) -> dict:
        if self._latest is None:
            raise SyncError("there is no newer version", "refused")
        if self.state != "ready":
            self._start("downloading", self._download)
        return self.status()

    def _start(self, state: str, work) -> None:
        with self._lock:
            if self.state in ("checking", "downloading"):
                return
            before, self.state, self.error = self.state, state, None
            self._next = time.monotonic() + CHECK_EVERY_S

        def run():
            try:
                self.state = work()
            except Exception as e:  # noqa: BLE001 - shown on the page
                if not isinstance(e, SyncError):
                    log.exception("app update: %s failed", state)
                self.error = str(e) if isinstance(e, SyncError) else f"{type(e).__name__}: {e}"
                self._next = time.monotonic() + CHECK_AGAIN_S
                self.state = "available" if state == "downloading" else before
        threading.Thread(target=run, name="app-update", daemon=True).start()

    def _check(self) -> str:
        drive = self._drive_open = self._open()
        manifest = f"app-{self.kind}.json"
        new = json.loads(drive.read(manifest)) if manifest in drive.list() else None
        if new is not None:
            m = _NAME.fullmatch(str(new.get("file")))
            if not m or m.group(1) != self.kind or not isinstance(new.get("code"), int) \
                    or not isinstance(new.get("size"), int) or not 0 < new["size"] <= MAX_APK_BYTES \
                    or not re.fullmatch(r"[0-9a-f]{64}", str(new.get("sha256"))):
                raise SyncError("the published version cannot be read; publish it again from the PC", "failed")
        if new is None or new["code"] <= self.code:
            self._latest = None
            for f in self.file.parent.glob("WatchTracker.*"):           # the version this one came from
                f.unlink(missing_ok=True)
            return "none"
        self._latest = new
        return "ready" if self._good() else "available"

    def _good(self) -> bool:
        return self.file.is_file() and self.file.stat().st_size == self._latest["size"] \
            and _sha256(self.file) == self._latest["sha256"]

    def _download(self) -> str:
        for pause in (2, 5, 10, None):                # a phone loses its network for a moment now and then
            try:
                found = self._check()
                break
            except SyncError as e:
                if e.code != "offline" or pause is None:
                    raise
                time.sleep(pause)
        if found != "available":                      # there already, or taken back
            return found
        new, part = self._latest, self.file.with_suffix(".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        tag = self.file.with_suffix(".sha256")        # which version the unfinished file belongs to
        if not tag.is_file() or tag.read_text() != new["sha256"]:
            for f in part.parent.glob(part.name + "*"):
                f.unlink()
            tag.write_text(new["sha256"])
        drive = self._drive_open

        def progress(n):
            self.done = n
        drive.fetch_file(new["file"], part, new["size"], progress)
        if part.stat().st_size != new["size"] or _sha256(part) != new["sha256"]:
            part.unlink(missing_ok=True)
            raise SyncError("the download was damaged; try again", "failed")
        part.replace(self.file)
        return "ready"


def main(argv: list[str]) -> int:
    from .paths import Paths
    if len(argv) != 5 or argv[0] != "publish" or not argv[3].isdigit():
        print(__doc__, file=sys.stderr)
        return 2
    acc = sync_drive.account(Paths.default())
    if acc is None:
        print("Sync is not connected: on the PC website open Settings > Sync > Connect Google Drive first.", file=sys.stderr)
        return 1
    try:
        info = publish(sync_drive.Drive(acc), Path(argv[1]), argv[2], int(argv[3]), argv[4])
    except SyncError as e:
        print(f"Not published: {e}", file=sys.stderr)
        return 1
    print(f"published {info['name']} ({info['size'] / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
