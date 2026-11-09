"""Turn anime-sh's uv.lock into a pip requirements file with hashes, holding the packages
anime-sh needs at runtime with the given extras, so that pip can check every download:

  python scripts\\uvlock_requirements.py apps\\anime-sh\\uv.lock tmp\\anime-sh-requirements.txt tui

Only what is reachable from the project counts: uv.lock also holds its development tools.
uv.lock may hold several versions of one package for different Python versions or platforms;
the markers decide, evaluated for the interpreter running this script.
"""

import sys
import tomllib
from pathlib import Path

from pip._vendor.packaging.markers import Marker


def applies(marker: str | None) -> bool:
    return not marker or Marker(marker).evaluate()


def package_applies(pkg: dict) -> bool:
    markers = pkg.get("resolution-markers")
    return not markers or any(applies(m) for m in markers)


def closure(data: dict, extras: list[str]) -> dict[str, dict]:
    versions: dict[str, list[dict]] = {}
    project = None
    for pkg in data.get("package", []):
        if "registry" in pkg.get("source", {}):
            versions.setdefault(pkg["name"], []).append(pkg)
        else:
            project = pkg
    if project is None:
        raise SystemExit("uv.lock names no project")

    def pick(dep: dict) -> dict | None:
        options = versions.get(dep["name"], [])
        if "version" in dep:
            options = [p for p in options if p["version"] == dep["version"]]
        fitting = [p for p in options if package_applies(p)] or options
        return fitting[0] if fitting else None

    chosen: dict[str, dict] = {}
    todo = list(project.get("dependencies", []))
    for extra in extras:
        todo += project.get("optional-dependencies", {}).get(extra, [])
    while todo:
        dep = todo.pop()
        if not applies(dep.get("marker")):
            continue
        pkg = pick(dep)
        if pkg is None:
            raise SystemExit(f"uv.lock has no usable version of {dep['name']}")
        added = pkg["name"] not in chosen
        chosen[pkg["name"]] = pkg
        if added:
            todo += pkg.get("dependencies", [])
        for extra in dep.get("extra", []):
            todo += pkg.get("optional-dependencies", {}).get(extra, [])
    return chosen


def hashes(pkg: dict) -> list[str]:
    files = list(pkg.get("wheels", []))
    if pkg.get("sdist"):
        files.append(pkg["sdist"])
    found = sorted({f["hash"] for f in files if str(f.get("hash", "")).startswith("sha256:")})
    if not found:
        raise SystemExit(f"uv.lock has no hash for {pkg['name']}")
    return found


def main(lock: str, out: str, *extras: str) -> int:
    data = tomllib.loads(Path(lock).read_text(encoding="utf-8"))
    chosen = closure(data, list(extras))
    lines = []
    for name in sorted(chosen):
        pkg = chosen[name]
        lines.append(f"{name}=={pkg['version']} " + " ".join(f"--hash={h}" for h in hashes(pkg)))
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(lines)} packages with hashes -> {out}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
