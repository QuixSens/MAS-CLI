"""Run the project's test suites and write tests\\results\\summary.json/.txt.

  python -s tests\\run_all.py [--perf] [--anime-sh] [--only unit|integration|perf|anime-sh]

Suites:
  unit         pure tracker logic (no player)
  integration  bundled mpv, anime-sh's real playback path, MovieBox's real
               launch/history code (via the probe), local HTTP stream
  web          the website: API, security envelope, real server process, and
               local playback through the bundled mpv (needs envs\\web, envs\\web-test)
  perf         measurements with the real background daemon (slow)
  anime-sh     anime-sh's own pytest suite on the patched source, with the
               bundled mpv on PATH (needs Setup-WatchTracker.ps1 -WithTests)
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
RESULTS = ROOT / "tests" / "results"


class Collector(unittest.TextTestResult):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.records = []
        self._t0 = {}

    def startTest(self, test):
        self._t0[test.id()] = time.time()
        super().startTest(test)

    def _rec(self, test, status, detail=""):
        self.records.append({"test": test.id(), "status": status,
                             "seconds": round(time.time() - self._t0.get(test.id(), time.time()), 2),
                             "detail": detail[-2000:]})

    def addSuccess(self, test):
        super().addSuccess(test)
        self._rec(test, "passed")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._rec(test, "failed", self._exc_info_to_string(err, test))

    def addError(self, test, err):
        super().addError(test, err)
        self._rec(test, "error", self._exc_info_to_string(err, test))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._rec(test, "skipped", reason)


def run_unittest(name: str, start: str, log) -> list[dict]:
    suite = unittest.TestLoader().discover(str(ROOT / start), top_level_dir=str(ROOT))
    runner = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=Collector)
    from tests.helpers import kill_test_players
    kill_test_players()          # a player left by an earlier failure would hold its test pipe
    try:
        res = runner.run(suite)
    finally:
        kill_test_players()
    for r in res.records:
        r["suite"] = name
    return res.records


def run_anime_sh(log, live: bool, src: Path | None = None) -> list[dict]:
    src = src or (ROOT / "apps" / "anime-sh")
    test_env = ROOT / "envs" / "anime-sh-test"
    if not test_env.exists():
        return [{"suite": "anime-sh", "test": "anime-sh pytest suite", "status": "skipped",
                 "detail": "envs\\anime-sh-test missing: run Setup-WatchTracker.ps1 -WithTests", "seconds": 0}]
    home = ROOT / "tmp" / "tests" / "anime-sh-pytest"
    home.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "ANIME_SH_HOME": str(home), "TMP": str(home), "TEMP": str(home),
        "PYTHONPYCACHEPREFIX": str(ROOT / "cache" / "pycache"), "PYTHONNOUSERSITE": "1",
        "PATH": os.pathsep.join([str(ROOT / "vendor" / "mpv"), str(ROOT / "vendor" / "ffmpeg"), env.get("PATH", "")]),
        "WATCHTRACKER_SPOOL_DIR": str(home / "spool"), "WATCHTRACKER_AUTOSTART": "0",
        "WATCHTRACKER_TEST_HEADLESS": "1",
        # PYTHONPATH (not sys.path in-process): many anime-sh tests start
        # `python -c ...` subprocesses that must import the same code.
        "PYTHONPATH": os.pathsep.join([str(src / "src"), str(ROOT / "envs" / "anime-sh"), str(test_env)]),
    })
    junit = home / "junit.xml"
    args = ["-q", "-p", "no:cacheprovider", f"--junitxml={junit}", "tests"]
    if not live:
        args += ["--deselect", "tests/integration/test_anikoto_live.py",
                 "--deselect", "tests/integration/test_hianime_live.py"]
    t0 = time.time()
    p = subprocess.run([str(ROOT / "vendor" / "python" / "python.exe"), "-s", "-m", "pytest", *args],
                       cwd=str(src), env=env, capture_output=True, timeout=3600)
    out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
    log.write(out)
    records = []
    if junit.exists():
        import xml.etree.ElementTree as ET
        for tc in ET.parse(junit).getroot().iter("testcase"):
            status, detail = "passed", ""
            for child in tc:
                if child.tag in ("failure", "error"):
                    status, detail = ("failed" if child.tag == "failure" else "error"), (child.get("message") or "")
                elif child.tag == "skipped":
                    status, detail = "skipped", child.get("message") or ""
            records.append({"suite": "anime-sh", "test": f"{tc.get('classname')}.{tc.get('name')}",
                            "status": status, "detail": detail[-1000:], "seconds": float(tc.get("time") or 0)})
    if not records:
        records.append({"suite": "anime-sh", "test": "anime-sh pytest suite", "status": "error",
                        "detail": out[-2000:], "seconds": round(time.time() - t0, 1)})
    return records


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--perf", action="store_true", help="include the slow performance measurements")
    ap.add_argument("--anime-sh", action="store_true", help="include anime-sh's own test suite")
    ap.add_argument("--live", action="store_true", help="include anime-sh's live provider tests (network)")
    ap.add_argument("--only", choices=["unit", "integration", "web", "perf", "anime-sh"])
    ap.add_argument("--anime-sh-src", help="run anime-sh's suite from another checkout (e.g. pristine upstream)")
    a = ap.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    log_path = RESULTS / f"test-log-{stamp}.txt"
    records = []
    with open(log_path, "w", encoding="utf-8") as log:
        plan = [("unit", "tests/unit"), ("integration", "tests/integration"), ("web", "tests/web")]
        if a.perf:
            plan.append(("perf", "tests/perf"))
        for name, start in plan:
            if a.only and a.only != name:
                continue
            print(f"== {name}", flush=True)
            if name == "web" and not ((ROOT / "envs" / "web").exists() and (ROOT / "envs" / "web-test").exists()):
                records.append({"suite": "web", "test": "website tests", "status": "skipped", "seconds": 0,
                                "detail": "envs\\web or envs\\web-test missing: run scripts\\Setup-Web.ps1 -WithTests"})
                continue
            records += run_unittest(name, start, log)
        if (a.anime_sh or a.only == "anime-sh") and a.only in (None, "anime-sh"):
            print("== anime-sh (pytest)", flush=True)
            records += run_anime_sh(log, a.live, Path(a.anime_sh_src) if a.anime_sh_src else None)
    counts = {}
    for r in records:
        counts.setdefault(r["suite"], {}).setdefault(r["status"], 0)
        counts[r["suite"]][r["status"]] += 1
    summary = {"run_at": time.strftime("%Y-%m-%d %H:%M:%S"), "counts": counts, "log": str(log_path),
               "tests": records}
    name = "summary-anime-sh-upstream" if a.anime_sh_src else "summary"
    (RESULTS / f"{name}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    lines = [f"Test run {summary['run_at']}"]
    for suite, c in counts.items():
        lines.append(f"  {suite:12s} " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    bad = [r for r in records if r["status"] in ("failed", "error")]
    for r in bad:
        lines.append(f"  [{r['status'].upper()}] {r['test']}: {r['detail'].strip().splitlines()[-1] if r['detail'] else ''}")
    text = "\n".join(lines)
    (RESULTS / f"{name}.txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
