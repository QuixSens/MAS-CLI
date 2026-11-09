"""Per-provider timing from the website's log.

  python scripts\\provider_timings.py [logs\\web.log ...]

The website writes one line per provider call ("timing provider=X op=Y ms=N result=Z").
This prints each provider and operation with its call count, median, 95th percentile and
how the calls ended. Rotated logs (web.log.1 and so on) are included by default.
"""

import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

LINE = re.compile(r"timing provider=(\S+) op=(\S+) ms=(\d+) result=(\S+)")


def summarize(lines) -> list[dict]:
    calls = defaultdict(list)
    results = defaultdict(Counter)
    for line in lines:
        m = LINE.search(line)
        if m:
            key = (m.group(1), m.group(2))
            calls[key].append(int(m.group(3)))
            results[key][m.group(4)] += 1
    rows = []
    for key in sorted(calls):
        ms = sorted(calls[key])
        p95 = ms[min(len(ms) - 1, round(0.95 * (len(ms) - 1)))]
        rows.append({"provider": key[0], "op": key[1], "calls": len(ms), "p50": round(statistics.median(ms)),
                     "p95": p95, "results": dict(results[key])})
    return rows


def main(argv) -> int:
    root = Path(__file__).resolve().parents[1]
    files = [Path(a) for a in argv] or sorted((root / "logs").glob("web.log*"))
    lines = []
    for f in files:
        try:
            lines += f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as e:
            print(f"cannot read {f}: {e}", file=sys.stderr)
    rows = summarize(lines)
    if not rows:
        print("No timing lines yet. They appear in logs\\web.log as providers are used.")
        return 0
    print(f"{'provider':<12} {'operation':<11} {'calls':>5} {'p50 ms':>7} {'p95 ms':>7}  results")
    for r in rows:
        ended = ", ".join(f"{k} {v}" for k, v in sorted(r["results"].items()))
        print(f"{r['provider']:<12} {r['op']:<11} {r['calls']:>5} {r['p50']:>7} {r['p95']:>7}  {ended}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
