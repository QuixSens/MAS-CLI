"""Website tests. Need envs\\web and envs\\web-test (scripts\\Setup-Web.ps1 -WithTests)."""

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (os.path.join(_ROOT, "envs", "web"), os.path.join(_ROOT, "envs", "web-test")):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(1, _p)
