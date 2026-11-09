"""Turn anime-sh's uv.lock into a pip constraints file, so the packages
installed into envs\\anime-sh are the exact versions upstream locked and tested.

  python scripts\\uvlock_constraints.py apps\\anime-sh\\uv.lock tmp\\anime-sh-constraints.txt

uv.lock may hold several resolutions of one package for different Python
versions/platforms ("resolution-markers"); only those whose markers match the
interpreter running this script are kept.
"""

import sys
import tomllib
from pathlib import Path

from pip._vendor.packaging.markers import Marker


def applies(pkg) -> bool:
    markers = pkg.get("resolution-markers")
    if not markers:
        return True
    return any(Marker(m).evaluate() for m in markers)


def main(lock: str, out: str) -> int:
    data = tomllib.loads(Path(lock).read_text(encoding="utf-8"))
    chosen: dict[str, set[str]] = {}
    for pkg in data.get("package", []):
        if "registry" not in pkg.get("source", {}):     # the project itself
            continue
        if applies(pkg):
            chosen.setdefault(pkg["name"], set()).add(pkg["version"])
    lines, ambiguous = [], []
    for name, versions in sorted(chosen.items()):
        if len(versions) == 1:
            lines.append(f"{name}=={next(iter(versions))}")
        else:
            ambiguous.append(f"{name} {sorted(versions)}")
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(lines)} pinned packages -> {out}" + (f"; left unpinned (ambiguous): {ambiguous}" if ambiguous else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
