"""Print an analyze.py result as a table:  show.py <analysis.json> [max_rows]"""
import json
import sys

a = json.load(open(sys.argv[1], encoding="utf-8"))
n = int(sys.argv[2]) if len(sys.argv) > 2 else 40
print(f"window {a['window_s']} s; columns: added modified removed bytes_added in_control open_by group")
for r in a["groups"][:n]:
    print(f"{r['added']:5} {r['modified']:4} {r['removed']:4} {r['bytes_added']:>11} ctl={int(r['in_control'])} "
          f"{','.join(r['open_by'])[:34]:34} {r['group']}")
print(f"... {max(0, len(a['groups']) - n)} more groups")
print("REG added:", a["reg"]["added"])
print("REG modified:", a["reg"]["modified"])
print("REG modified, not in control:", a["reg"]["modified_not_in_control"])
print("tracked processes:", sorted({p[0] for p in a["tracked_processes"]}))
