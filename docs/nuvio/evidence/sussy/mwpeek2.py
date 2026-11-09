import gzip, re, time, urllib.parse, urllib.request
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
def get(u, tries=3):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=20) as r:
                b = r.read(2000000)
                if b[:2] == b"\x1f\x8b": b = gzip.decompress(b)
                return b.decode("utf-8", "replace"), i + 1
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:90]}"; time.sleep(1.5)
    return None, last
for t in ["Oppenheimer", "Dune: Part Two", "Dangal", "3 Idiots", "Masaan"]:
    b, n = get("https://fsharetv.co/search?q=" + urllib.parse.quote(t))
    if b is None: print("fsharetv", t, "FAILED", n); continue
    links = re.findall(r'href="(/movie/[^"]+)"', b)
    print(f"fsharetv {t!r}: tries={n} movie-item={b.count('movie-item')} /movie/ links={len(set(links))}", sorted(set(links))[:3])
for t in ["Oppenheimer", "Dangal", "3 Idiots", "Masaan"]:
    h, n = get("https://hdrezka.ag/engine/ajax/search.php?q=" + urllib.parse.quote(t))
    print(f"hdrezka {t!r}:", "FAILED " + str(n) if h is None else re.findall(r'<span class="enty">([^<]+)</span> \(([^)]+)\)', h)[:4])
for tm in (872585, 360814):
    v, n = get(f"https://vidsrc.su/embed/movie/{tm}")
    print(f"vidsrc.su {tm}: bytes={len(v or '')} server-entries={len(re.findall(r'label: .Server ', v or ''))} scripts={re.findall(r'<script[^>]+src=\"([^\"]+)\"', v or '')[:4]}")
