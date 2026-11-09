"""Entry point for the portable watch tracker.

Run with the bundled interpreter: ``vendor\\python\\python.exe -s -E src\\watchtracker_main.py``.
``-s``/``-E`` keep user site-packages and PYTHON* variables out; this file puts
its own directory on sys.path so no environment variable is needed.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from watchtracker.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
