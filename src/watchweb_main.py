"""Entry point for the website (Start-Web.ps1 / Stop-Web.ps1).

Run with the bundled interpreter: ``vendor\\python\\python.exe -s -E src\\watchweb_main.py <command>``.

  start [--browser edge|default|none]   start the server if needed and open the site
  stop | status                         stop / report the running server
  serve                                 run the server in this process (used by start)

Its packages come from envs\\web only (put on sys.path here, like the tracker's
own entry point does for src).
"""

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.join(ROOT, "envs", "web"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="watchweb")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--browser", choices=["edge", "default", "none"], default="edge")
    sub.add_parser("stop")
    sub.add_parser("status")
    s = sub.add_parser("serve")
    s.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)

    from pathlib import Path

    from watchtracker.config import load_config
    from watchtracker.paths import Paths
    from watchweb import launcher

    paths = Paths.default()
    paths.ensure()
    root = Path(ROOT)
    if a.cmd == "start":
        return launcher.start(paths, root, a.browser)
    if a.cmd == "stop":
        return launcher.stop(paths)
    if a.cmd == "status":
        return launcher.status(paths)
    if not os.path.isdir(os.path.join(ROOT, "envs", "web", "starlette")):
        sys.stderr.write("envs\\web is missing: run .\\scripts\\Setup-Web.ps1\n")
        return 2
    from watchweb import server
    return server.serve(paths, load_config(paths.config_file), frontend_dir=root / "web" / "dist",
                        verbose=a.verbose)


if __name__ == "__main__":
    sys.exit(main())
