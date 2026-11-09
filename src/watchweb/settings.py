"""Website settings that the user changes from the browser: data\\web\\settings.json.

Only the local-media library folders live here today. They are validated on
the way in; anything the browser sends is a request, never trusted as a path.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

MAX_ROOTS = 50
_DRIVE_PATH = re.compile(r"^[A-Za-z]:\\")


class SettingsError(ValueError):
    pass


def validate_root(raw) -> str:
    """A local folder the user wants in the library, in canonical form.

    Accepted: an absolute path on a lettered drive that exists and is a
    directory. Rejected: relative paths, UNC shares (\\\\server\\share),
    device and extended paths (\\\\?\\, \\\\.\\), NUL bytes, overlong input."""
    if not isinstance(raw, str):
        raise SettingsError("path must be a string")
    value = raw.strip().strip('"')
    if not value or len(value) > 1000 or "\0" in value:
        raise SettingsError("enter a folder path, for example D:\\Videos")
    value = value.replace("/", "\\")
    if value.startswith("\\\\"):
        raise SettingsError("network shares and device paths are not supported; use a folder on a local drive")
    if not _DRIVE_PATH.match(value + ("\\" if len(value) == 2 else "")):
        raise SettingsError("use a full path that starts with a drive letter, for example D:\\Videos")
    p = Path(value)
    try:
        resolved = p.resolve(strict=True)
    except (OSError, RuntimeError):
        raise SettingsError(f"folder not found: {value}") from None
    if not resolved.is_dir():
        raise SettingsError(f"not a folder: {value}")
    out = str(resolved)
    if out.startswith("\\\\"):
        raise SettingsError("that folder points to a network location, which is not supported")
    return out


class WebSettings:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError):
            data = {}
        roots = [r for r in data.get("local_roots", []) if isinstance(r, str)]
        return {"local_roots": roots}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def roots(self) -> list[str]:
        return self.load()["local_roots"]

    def add_root(self, raw) -> list[str]:
        root = validate_root(raw)
        with self._lock:
            data = self.load()
            roots = data["local_roots"]
            if any(os.path.normcase(r) == os.path.normcase(root) for r in roots):
                return roots
            if len(roots) >= MAX_ROOTS:
                raise SettingsError(f"at most {MAX_ROOTS} library folders")
            roots.append(root)
            self._save(data)
            return roots

    def remove_root(self, raw) -> list[str]:
        if not isinstance(raw, str):
            raise SettingsError("path must be a string")
        with self._lock:
            data = self.load()
            before = len(data["local_roots"])
            data["local_roots"] = [r for r in data["local_roots"] if os.path.normcase(r) != os.path.normcase(raw)]
            if len(data["local_roots"]) == before:
                raise SettingsError("that folder is not in the library")
            self._save(data)
            return data["local_roots"]
