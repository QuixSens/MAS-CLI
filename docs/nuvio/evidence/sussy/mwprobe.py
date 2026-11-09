"""sussy-code/providers liveness: each enabled source's FIRST lookup request only (search or id page).
No embed/stream links are followed. Usage: python -I mwprobe.py <out.json>"""
import html as H, json, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
# title, year, tmdb, imdb (ids Wikidata-verified in the previous round / watch.db; Dune checked below)
TITLES = [("Oppenheimer", 2023, 872585, "tt15398776", "control"), ("Dune: Part Two", 2024, 693134, "tt15239678", "control"),
          ("Dangal", 2016, 360814, "tt5074352", "hindi"), ("3 Idiots", 2009, 20453, "tt1187043", "hindi"),
          ("Chhichhore", 2019, 596650, "tt9052870", "hindi"), ("Masaan", 2015, 336203, "tt4635372", "hindi"),
          ("Laapataa Ladies", 2024, 1163194, "tt21626284", "hindi"), ("Sholay", 1975, 12259, "tt0073707", "hindi")]
LOG = []


def norm(s):
    s = unicodedata.normalize("NFKD", H.unescape(re.sub("<[^>]+>", "", s or ""))).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def get(url, headers=None):
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})}), timeout=20) as r:  # noqa: S310
            st, body = r.status, r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        st, body = e.code, e.read(200_000).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:120]}", "ms": int((time.time() - t0) * 1000)}, ""
    low = body.lower()
    meta = {"http": st, "ms": int((time.time() - t0) * 1000), "bytes": len(body),
            "cloudflare_challenge": "just a moment" in low or "cf-chl" in low or "challenge-platform" in low}
    return meta, body


def search(name, url, item_re, title, year):
    meta, body = get(url)
    items = [norm("".join(m) if isinstance(m, tuple) else m) for m in re.findall(item_re, body, re.S | re.I)]
    t = norm(title)
    meta.update(n_items=len(items), match=any(i == t or i.startswith(t + " ") for i in items), sample=items[:3])
    return meta


def probe(title, year, tmdb, imdb):
    q = urllib.parse.quote(title)
    out = {}
    out["fsharetv"] = search("fsharetv", f"https://fsharetv.co/search?q={q}", r'class="movie-item".*?<b>(.*?)</b>', title, year)
    out["mp4hydra"] = search("mp4hydra", f"https://mp4hydra.org/search?q={q}", r'class="search-details".*?<a[^>]*>(.*?)</a>', title, year)
    out["soapertv"] = search("soapertv", f"https://soaper.live/search.html?keyword={q}", r'class="thumbnail".*?<h5>\s*<a[^>]*>(.*?)</a>', title, year)
    out["tugaflix"] = search("tugaflix", f"https://tugaflix.best/filmes/?s={q}", r'class="poster".*?<a[^>]*title="([^"(]+)', title, year)
    out["hdrezka"] = search("hdrezka", f"https://hdrezka.ag/engine/ajax/search.php?q={q}",
                            r'<a href="[^"]+"><span class="enty">([^<]+)</span> \(', title, year)
    meta, body = get(f"https://ridomovies.tv/core/api/search?q={q}")
    try:
        items = [norm(x.get("title")) for x in json.loads(body)["data"]["items"]]
        meta.update(n_items=len(items), match=norm(title) in items, sample=items[:3])
    except Exception:  # noqa: BLE001
        meta.update(parse="not JSON")
    out["ridomovies"] = meta
    # id-based first requests: report only whether the page answers and how big it is / how many entries it lists
    meta, body = get(f"https://autoembed.cc/embed/player.php?id={tmdb}")
    m = re.search(r'"file": (\[.*?\])', body, re.S)
    labels = re.findall(r'"title"\s*:\s*"([^"]+)"', m.group(1)) if m else []
    meta.update(file_entries=len(labels), labels=labels)          # stream URLs deliberately not recorded
    out["autoembed"] = meta
    meta, body = get(f"https://vidsrc.su/embed/movie/{tmdb}")
    out["vidsrcsu"] = meta
    meta, body = get(f"https://embed.warezcdn.link/filme/{imdb}")
    meta.update(audio_buttons=len(re.findall(r"data-load-[a-z-]*audio|audio-selector|data-audio", body, re.I)))
    out["warezcdn"] = meta
    return out


if __name__ == "__main__":
    res = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "homepages": {}, "titles": []}
    for name, url in [("ee3 (login required)", "https://ee3.me"), ("ee3 alt", "https://rips.cc")]:
        res["homepages"][name] = get(url)[0]
    for title, year, tmdb, imdb, kind in TITLES:
        row = {"title": title, "year": year, "kind": kind, **probe(title, year, tmdb, imdb)}
        res["titles"].append(row)
        print(f"{title} ({year}) [{kind}]")
        for k, v in row.items():
            if isinstance(v, dict):
                print(f"   {k:10}", {x: v.get(x) for x in ("http", "error", "ms", "cloudflare_challenge", "n_items", "match", "sample", "file_entries", "labels", "bytes", "audio_buttons") if x in v})
        time.sleep(0.5)
    print("homepages:", res["homepages"])
    json.dump(res, open(sys.argv[1], "w", encoding="utf-8"), indent=1)
