"""Run anime-sh from envs\\anime-sh with the bundled Python.

Started by `watch launch anime` / run-anime.ps1, which also set the process-
local environment (ANIME_SH_HOME, bundled mpv on PATH, TMP). envs\\anime-sh is
a `pip install --target` directory, so it is put on sys.path here; its
*.dist-info metadata is what makes anime-sh's provider entry points load.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "envs", "anime-sh"))

if not os.environ.get("ANIME_SH_HOME"):
    sys.stderr.write("ANIME_SH_HOME is not set; start anime-sh with run-anime.ps1 so its state stays in this folder.\n")
    sys.exit(2)

from anime_sh.cli.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
