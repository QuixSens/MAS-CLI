import json, sys, time, urllib.request, urllib.error
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
D = json.load(open(sys.argv[1], encoding="utf-8"))
targets = {"movies4u": D["movies4u"], "zinkmovies": D["zinkmovies"], "vegamovies": D["vegamovies"], "cinefreak": D["cinefreak"],
  "hindmoviez": D["hindmoviez"], "UHDMovies": D["UHDMovies"], "moviesmod": D["moviesmod"], "moviesdrive": D["moviesdrive"],
  "HDHUB4u": D["HDHUB4u"], "4khdhub": D["4khdhub"], "hubcloud": D["hubcloud"],
  "einthusan": "https://einthusan.tv", "desiflix(manifest)": "https://manifest.desitvhub.eu.org", "movieblast": "https://app.cloud-mb.xyz",
  "xpass": "https://play.xpass.top", "1shows": "https://www.1shows.org", "goated": "https://goated.cx", "allmovieland": "https://allmovieland.you",
  "ctgmovies": "https://ctgmovies.com", "fibwatch": D["fibwatch"], "gramcinema": "https://bollywood.eu.org", "movieshunt": "https://abhilinks.site",
  "moonflix": "https://player.moonflix.website", "hdhub4u-search": "https://search.hdhub4u.glass"}
for name, url in targets.items():
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15) as r:
            st, body, final = r.status, r.read(400000).decode("utf-8", "replace"), r.geturl()
    except urllib.error.HTTPError as e:
        st, body, final = e.code, e.read(100000).decode("utf-8", "replace"), url
    except Exception as e:
        print(f"{name:20} {url:45} ERROR {type(e).__name__}: {str(e)[:70]}"); continue
    cf = "just a moment" in body.lower() or "cf-chl" in body.lower()
    print(f"{name:20} {url:45} HTTP {st} {int((time.time()-t0)*1000)}ms cf_challenge={cf} final={final[:60]}")
