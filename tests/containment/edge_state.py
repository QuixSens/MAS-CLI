"""The user's own Edge state, read-only: PreferenceMACs key times and the newest
file time in each profile of the default User Data folder. Used before/after a
website session to show the user's own browser was not touched.

  edge_state.py <out.json>
"""

import datetime
import json
import os
import sys
import winreg
from pathlib import Path


def ft(v):
    return (datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=v // 10)).isoformat(timespec="seconds") + "Z"


def main():
    out = {"registry": {}, "user_data": {}}
    base = r"Software\Microsoft\Edge\PreferenceMACs"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
            n = winreg.QueryInfoKey(k)[0]
            names = [winreg.EnumKey(k, i) for i in range(n)]
        for name in names:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + "\\" + name) as k:
                out["registry"][name] = ft(winreg.QueryInfoKey(k)[2])
    except OSError:
        pass
    ud = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Edge" / "User Data"
    if ud.exists():
        for entry in ud.iterdir():
            if entry.is_dir() and (entry.name.startswith("Profile") or entry.name == "Default"):
                newest = 0.0
                for dirpath, _dirs, files in os.walk(entry):
                    for f in files:
                        try:
                            newest = max(newest, os.stat(os.path.join(dirpath, f)).st_mtime)
                        except OSError:
                            pass
                out["user_data"][entry.name] = datetime.datetime.fromtimestamp(newest).isoformat(timespec="seconds")
        ls = ud / "Local State"
        if ls.exists():
            out["user_data"]["Local State"] = datetime.datetime.fromtimestamp(ls.stat().st_mtime).isoformat(timespec="seconds")
    Path(sys.argv[1]).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out))


if __name__ == "__main__":
    main()
