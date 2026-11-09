"""Child-process helpers for launchers."""

from __future__ import annotations

import signal
import subprocess


def run_foreground(cmd: list[str], *, env: dict, cwd: str) -> int:
    """Run an interactive child in this console and wait for it.

    Ctrl+C is delivered to every process on the console; the launcher ignores
    it while the child runs, so the child (a TUI, or mpv) decides what Ctrl+C
    means and the launcher still gets to run its after-exit steps."""
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        proc = subprocess.Popen(cmd, env=env, cwd=cwd)
        while True:
            try:
                return proc.wait()
            except KeyboardInterrupt:
                continue
    finally:
        signal.signal(signal.SIGINT, previous)
