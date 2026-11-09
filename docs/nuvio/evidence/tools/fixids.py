import json, sys, time, urllib.parse, urllib.request
sys.path.insert(0, sys.argv[1]); import probe  # tools dir only (no untrusted code there)
UA = {"User-Agent": "WatchTrackerAudit/0.1 (local feasibility probe; single user)"}
def j(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r: return json.loads(r.read())
FILMS = {"Q11424", "Q24869", "Q506240", "Q202866"}
out = {}
for title, year in [("Maharaj", 2024), ("Pyaasa", 1957), ("Andaz Apna Apna", 1994), ("Laapataa Ladies", 2024), ("Stree 2", 2024), ("Chhaava", 2025)]:
    s = j("https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language=en&type=item&limit=7&search=" + urllib.parse.quote(title))
    ids = [x["id"] for x in s.get("search", [])]
    ents = j("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims|labels&languages=en&ids=" + "|".join(ids))["entities"]
    best = None
    for q in ids:
        c = ents[q].get("claims", {})
        inst = {x["mainsnak"].get("datavalue", {}).get("value", {}).get("id") for x in c.get("P31", [])}
        yrs = {int(x["mainsnak"]["datavalue"]["value"]["time"][1:5]) for x in c.get("P577", []) if "datavalue" in x["mainsnak"]}
        imdb = [x["mainsnak"]["datavalue"]["value"] for x in c.get("P345", []) if "datavalue" in x["mainsnak"]]
        if inst & FILMS and any(abs(y - year) <= 1 for y in yrs) and imdb:
            best = {"qid": q, "label": ents[q]["labels"].get("en", {}).get("value"), "imdb": imdb[0], "years": sorted(yrs),
                    "tmdb": [x["mainsnak"]["datavalue"]["value"] for x in c.get("P4947", []) if "datavalue" in x["mainsnak"]][:1]}
            break
    out[title] = best
    print(title, year, best, flush=True)
    if best:
        aliases = {"Pyaasa": ["pyasa"], "Andaz Apna Apna": ["andaaz apna apna"], "Laapataa Ladies": ["lost ladies", "laapata ladies"],
                   "Stree 2": ["stree 2 sarkate ka aatank"], "Chhaava": ["chhava", "chaava"]}.get(title, [])
        r = probe.probe_moviesdrive(title, year, best["imdb"], aliases)
        print("   moviesdrive:", r["status"], {q: [(m["title"][:95], m["imdb_id"]) for m in d.get("matches", [])] for q, d in r["by_query"].items()}, flush=True)
    time.sleep(0.5)
