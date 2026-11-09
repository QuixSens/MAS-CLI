"""Screenshots of the website's pages through the real sign-in flow, with
headless Edge (project-local profile and temp folder).

  vendor\\python\\python.exe -s -E tests\\web\\screenshots.py <out-dir> [page ...]

Uses the running website (or starts it) for whatever data directory is active
(WATCHTRACKER_DATA_DIR, else data\\). Pages: home continue history stats
watchlist local settings discover media/<id>. Read-only: it only opens pages.
"""

import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from watchtracker.paths import Paths  # noqa: E402
from watchweb import launcher  # noqa: E402


def main():
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pages = sys.argv[2:] or ["home", "continue", "history", "stats", "watchlist", "local", "settings"]
    paths = Paths.default()
    info = launcher.start_server(paths, ROOT)
    if info is None:
        raise SystemExit("website did not start")
    edge = launcher.find_edge()
    profile = ROOT / "tmp" / "screenshots-profile"
    tmp = ROOT / "tmp" / "browser"
    tmp.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "TMP": str(tmp), "TEMP": str(tmp)}
    width = int(os.environ.get("SHOT_WIDTH", "1440"))
    height = int(os.environ.get("SHOT_HEIGHT", "1100"))
    for page in pages:
        token = launcher._call(info, "/_launcher/token")["token"]
        url = f"http://127.0.0.1:{info['port']}/launch?t={token}&next={urllib.parse.quote('#/' + page)}"
        png = out / (re.sub(r"[^A-Za-z0-9._-]+", "-", page).strip("-") + f"-{width}.png")
        subprocess.run([str(edge), "--headless=new", f"--user-data-dir={profile}", "--profile-directory=WatchTracker",
                        "--no-first-run", "--disable-gpu", "--hide-scrollbars", f"--window-size={width},{height}",
                        f"--virtual-time-budget={os.environ.get('SHOT_BUDGET_MS', '6000')}", f"--screenshot={png}", url],
                       env=env, capture_output=True, timeout=180)
        print(png, png.exists())


if __name__ == "__main__":
    main()
