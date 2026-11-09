import json, sys, time
sys.argv = [sys.argv[0], "o", sys.argv[2], sys.argv[3], sys.argv[4]] ; sys.path.insert(0, sys.argv[0].rsplit("/", 1)[0])
import probe
res = json.load(open(sys.argv[2].replace("domains.json", "results.json"), encoding="utf-8"))
b = probe.BridgeClient()
print("== 4KHDHub control searches")
for q in ("Oppenheimer", "Dune Part Two", "Thunderbolts", "Dangal", "Animal", "Jawan", "Pathaan", "RRR", "Kalki"):
    r, ms = b.call("search", provider="fourkhdhub", q=q)
    items = r.get("result") or []
    print(f"  {q!r:16} ok={r.get('ok')} n={len(items)} {ms}ms", [(i['title'], i.get('year')) for i in items[:4]])
    time.sleep(0.3)
print("== MovieBox release metadata (Hindi-tagged subject first)")
out = {}
for t in res["titles"]:
    ms_ = t["moviebox"].get("matches") or []
    if not ms_: continue
    m = next((x for x in ms_ if "[hindi]" in x["title"].lower()), ms_[0])
    t0 = time.time()
    r, ms = b.call("releases", provider="moviebox", subject=m["id"], season=0, episode=0)
    rels = r.get("result") or []
    rows = [(x.get("resolution"), x.get("quality"), round((x.get("size_bytes") or 0) / 2**30, 2), x.get("codec"), x.get("language"), "dash" if x.get("dash") else "") for x in rels]
    out[f"{t['title']} ({t['year']})"] = {"subject_title": m["title"], "ok": r.get("ok"), "error": r.get("error"), "ms": ms, "releases": rows}
    print(f"  {t['title']} ({t['year']}) -> {m['title']!r} ok={r.get('ok')} {ms}ms n={len(rels)}", sorted({x[0] for x in rows if x[0]}, reverse=True), r.get("error") or "")
    time.sleep(0.4)
b.close()
json.dump(out, open(sys.argv[2].replace("domains.json", "moviebox_releases.json"), "w", encoding="utf-8"), indent=1)
