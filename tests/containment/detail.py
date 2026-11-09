"""List the individual changes in a snapshot diff, minus noise folders, and the
files a traced process tree had open outside the project.

  detail.py <diff.json> [--trace t.jsonl] [--skip <substring> ...] [--max N]
"""
import argparse
import json
from collections import Counter, defaultdict

ap = argparse.ArgumentParser()
ap.add_argument("diff")
ap.add_argument("--trace", action="append", default=[])
ap.add_argument("--skip", action="append", default=[])
ap.add_argument("--max", type=int, default=25)
a = ap.parse_args()
skip = [s.lower() for s in a.skip]
d = json.load(open(a.diff, encoding="utf-8"))


def shown(p):
    return not any(s in p.lower() for s in skip)


for label, items in (("ADDED", [(p, f"{k} {s}") for p, k, s in d["fs"]["added"]]),
                     ("MODIFIED", [(p, str(s)) for p, s in d["fs"]["modified"]]),
                     ("REMOVED", [(p, "") for p in d["fs"]["removed"]])):
    keep = [x for x in items if shown(x[0])]
    print(f"== {label}: {len(keep)} shown of {len(items)}")
    for p, extra in keep[: a.max]:
        print(f"   {p}  {extra}")
    if len(keep) > a.max:
        print(f"   ... {len(keep) - a.max} more")
print("== REG added:", d["reg"]["added"], "\n== REG modified:", d["reg"]["modified"])

for t in a.trace:
    names = {}
    outside = defaultdict(Counter)
    for line in open(t, encoding="utf-8"):
        r = json.loads(line)
        if r["kind"] == "proc":
            names[r["pid"]] = r["name"]
        elif r["kind"] == "file" and "\\mas-cli\\" not in r["path"].lower():
            parts = r["path"].split("\\")
            outside[r["name"]]["\\".join(parts[:7])] += 1
    print(f"== TRACE {t}: processes {sorted(set(names.values()))}")
    for name, c in outside.items():
        for folder, n in c.most_common(12):
            print(f"   {name:24} {n:4}  {folder}")
