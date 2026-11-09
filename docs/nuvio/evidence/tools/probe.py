"""Catalog-presence probe: search/listing endpoints only. No link resolution, no playback.

Usage: python -I probe.py <out.json> <domains.json> <bridge.exe> <scratch_state_dir>
"""
import json, os, re, subprocess, sys, time, unicodedata, urllib.parse, urllib.request, html as htmlmod

OUT, DOMAINS, BRIDGE, STATE = sys.argv[1:5]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
WD_UA = "WatchTrackerAudit/0.1 (local feasibility probe; single user)"

# (query title, year, imdb, aliases)  - Hindi-language films unless noted
TITLES = [
    ("Maharaj", 2024, "tt14199380", []),
    ("Vikram Vedha", 2022, "tt13131350", []),
    ("Vikram Vedha", 2017, "tt6148156", []),             # Tamil original (in library)
    ("Maharaja", 2024, "tt26548265", []),                 # Tamil, Hindi dub (in library)
    ("Dangal", 2016, "tt5074352", []),
    ("3 Idiots", 2009, "tt1187043", ["three idiots"]),
    ("Sholay", 1975, "tt0073707", []),
    ("Pyaasa", 1957, "tt0050825", ["pyasa"]),
    ("Jaane Bhi Do Yaaro", 1983, "tt0085743", ["jane bhi do yaaro"]),
    ("Andaz Apna Apna", 1994, "tt0109206", ["andaaz apna apna"]),
    ("Kabhi Khushi Kabhie Gham", 2001, "tt0248126", ["kabhi khushi kabhi gham", "k3g"]),
    ("Gangs of Wasseypur", 2012, "tt1954470", []),
    ("The Lunchbox", 2013, "tt2350496", ["lunchbox", "dabba"]),
    ("Masaan", 2015, "tt4635372", ["fly away solo"]),
    ("Tumbbad", 2018, "tt8239946", ["tumbad"]),
    ("Chhichhore", 2019, "tt9052870", ["chhichore", "chichhore"]),
    ("Sardar Udham", 2021, "tt10280296", []),
    ("Laapataa Ladies", 2024, "tt23289160", ["lost ladies", "laapata ladies"]),
    ("Stree 2", 2024, "tt27744786", ["stree 2 sarkate ka aatank"]),
    ("Chhaava", 2025, "tt15433956", ["chhava", "chaava"]),
]

LOG = []


def norm(s):
    s = unicodedata.normalize("NFKD", htmlmod.unescape(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def title_hit(cand, title, aliases):
    c = norm(cand)
    for t in [title] + aliases:
        n = norm(t)
        if c == n or c.startswith(n + " ") or (" " + n + " ") in (" " + c + " "):
            return True
    return False


def years_in(s):
    return [int(y) for y in re.findall(r"(?<!\d)(19[3-9]\d|20[0-3]\d)(?!\d)", s or "")]


def get(url, *, headers=None, timeout=20, as_json=False):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:  # noqa: S310
            body = r.read(3_000_000)
            status, final = r.status, r.geturl()
    except urllib.error.HTTPError as e:
        body, status, final = e.read(200_000), e.code, url
    except Exception as e:  # noqa: BLE001
        LOG.append({"url": url, "error": f"{type(e).__name__}: {e}"[:200], "ms": int((time.time() - t0) * 1000)})
        return None, None, None
    ms = int((time.time() - t0) * 1000)
    text = body.decode("utf-8", "replace")
    cf = status in (403, 503) and ("cloudflare" in text.lower() or "cf-chl" in text.lower() or "just a moment" in text.lower())
    LOG.append({"url": url, "status": status, "final": final, "ms": ms, "bytes": len(body), "cloudflare_challenge": cf})
    if as_json:
        try:
            return status, json.loads(text), final
        except ValueError:
            return status, None, final
    return status, text, final


QUAL = re.compile(r"(2160p|4k|uhd|1080p|720p|480p|remux|web-?dl|blu-?ray|hdrip|hdtc|hdts|cam(?:rip)?|pre-?dvd|hevc|x265|x264|10bit|hdr|dolby vision|\bdv\b|dual audio|hindi|tamil|telugu|english|esubs?|ddp?5\.?1|atmos)", re.I)


def tags(s):
    return sorted({m.lower() for m in QUAL.findall(s or "")})


# ---------------------------------------------------------------- existing sources: the real bridge
class BridgeClient:
    def __init__(self):
        for d in ("config", "data", "cache", "logs", "tmp"):
            os.makedirs(os.path.join(STATE, d), exist_ok=True)
        with open(os.path.join(STATE, "config", "config.json"), "w", encoding="utf-8") as f:
            json.dump({"auto_update": False, "default_player": "mpv"}, f)
        env = os.environ.copy()
        env.update({"MOVIEBOX_CONFIG_DIR": os.path.join(STATE, "config"), "MOVIEBOX_DATA_DIR": os.path.join(STATE, "data"),
                    "MOVIEBOX_CACHE_DIR": os.path.join(STATE, "cache"), "MOVIEBOX_LOG_DIR": os.path.join(STATE, "logs"),
                    "TMP": os.path.join(STATE, "tmp"), "TEMP": os.path.join(STATE, "tmp")})
        env.pop("MOVIEBOX_BRIDGE_TEST_OPS", None)
        self.p = subprocess.Popen([BRIDGE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env=env, cwd=STATE, creationflags=0x08000000)
        self.n = 0

    def call(self, op, **kw):
        self.n += 1
        t0 = time.time()
        self.p.stdin.write((json.dumps({"id": self.n, "op": op, **kw}) + "\n").encode())
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                return {"ok": False, "error": {"kind": "bridge_exit"}}, 0
            r = json.loads(line)
            if r.get("id") == self.n:
                return r, int((time.time() - t0) * 1000)

    def close(self):
        try:
            self.p.stdin.write(b'{"id":0,"op":"shutdown"}\n'); self.p.stdin.flush(); self.p.wait(10)
        except Exception:  # noqa: BLE001
            self.p.kill()


def probe_bridge(b, provider, title, year, aliases):
    r, ms = b.call("search", provider=provider, q=title)
    if not r.get("ok"):
        return {"status": "error", "error": r.get("error"), "ms": ms}
    hits = []
    for it in r["result"]:
        t, y = it.get("title", ""), it.get("year") or ""
        yy = years_in(str(y)) or years_in(t)
        if title_hit(t, title, aliases) and (not yy or any(abs(v - year) <= 1 for v in yy)):
            hits.append({"title": t, "year": y, "type": it.get("media_type"), "id": it.get("id", {}).get("value")})
    return {"status": "found" if hits else "not_found", "n_results": len(r["result"]), "matches": hits[:5], "ms": ms}


# ---------------------------------------------------------------- Nuvio-module search steps, re-implemented
def probe_hdhub4u(title, year, aliases):
    today = time.strftime("%Y-%m-%d")
    url = ("https://search.hdhub4u.glass/collections/post/documents/search?q=" + urllib.parse.quote(title)
           + "&query_by=post_title,category&query_by_weights=4,2&sort_by=sort_by_date:desc&limit=15"
           + "&highlight_fields=none&use_cache=true&page=1&analytics_tag=" + today)
    st, data, _ = get(url, as_json=True, headers={"Referer": DOM.get("HDHUB4u", "") + "/"})
    if not isinstance(data, dict):
        return {"status": "error", "http": st}
    hits = []
    for h in data.get("hits", []):
        d = h.get("document", {})
        t = d.get("post_title", "")
        yy = years_in(t)
        if title_hit(t, title, aliases) and (not yy or any(abs(v - year) <= 1 for v in yy)):
            hits.append({"title": t, "tags": tags(t), "permalink": d.get("permalink")})
    return {"status": "found" if hits else "not_found", "n_results": len(data.get("hits", [])), "matches": hits[:6]}


def probe_moviesdrive(title, year, imdb, aliases):
    base = DOM.get("moviesdrive", "").rstrip("/")
    out = {}
    for q in ([imdb] if imdb else []) + [title]:
        st, data, _ = get(f"{base}/search.php?q={urllib.parse.quote(q)}&page=1", as_json=True, headers={"Referer": base + "/"})
        if not isinstance(data, dict):
            out[q] = {"http": st}
            continue
        docs = [h.get("document", {}) for h in data.get("hits", [])]
        if q == imdb:
            m = [d for d in docs if d.get("imdb_id") == imdb]
        else:
            m = [d for d in docs if title_hit(d.get("post_title", ""), title, aliases)
                 and (not years_in(d.get("post_title")) or any(abs(v - year) <= 1 for v in years_in(d.get("post_title"))))]
        out[q] = {"n_results": len(docs), "matches": [{"title": d.get("post_title"), "tags": tags(d.get("post_title")),
                                                       "imdb_id": d.get("imdb_id")} for d in m[:6]]}
        if m:
            break
        time.sleep(0.4)
    found = any(v.get("matches") for v in out.values())
    errored = all("http" in v for v in out.values())
    return {"status": "found" if found else ("error" if errored else "not_found"), "by_query": out}


def probe_html_search(base, path_fmt, item_re, title, year, aliases):
    url = base.rstrip("/") + path_fmt.format(q=urllib.parse.quote_plus(title))
    st, text, final = get(url, headers={"Referer": base.rstrip("/") + "/"})
    if text is None:
        return {"status": "error"}
    if st != 200:
        cf = LOG[-1].get("cloudflare_challenge")
        return {"status": "blocked" if cf else "error", "http": st, "cloudflare_challenge": cf}
    found = [("".join(m) if isinstance(m, tuple) else m) for m in re.findall(item_re, text, re.S | re.I)]
    items = [htmlmod.unescape(re.sub("<[^>]+>", "", m)).strip() for m in found]
    hits = [t for t in items if title_hit(t, title, aliases)
            and (not years_in(t) or any(abs(v - year) <= 1 for v in years_in(t)))]
    return {"status": "found" if hits else "not_found", "n_results": len(items),
            "matches": [{"title": t[:160], "tags": tags(t)} for t in hits[:6]]}


def wikidata_check(imdb):
    url = ("https://www.wikidata.org/w/api.php?action=query&list=search&format=json&srlimit=1&srsearch="
           + urllib.parse.quote(f"haswbstatement:P345={imdb}"))
    st, data, _ = get(url, as_json=True, headers={"User-Agent": WD_UA})
    try:
        qid = data["query"]["search"][0]["title"]
    except (TypeError, KeyError, IndexError):
        return None
    st, ent, _ = get(f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json", as_json=True, headers={"User-Agent": WD_UA})
    try:
        e = ent["entities"][qid]
        lab = e["labels"].get("en", {}).get("value")
        tm = [c["mainsnak"]["datavalue"]["value"] for c in e["claims"].get("P4947", [])]
        dates = [c["mainsnak"]["datavalue"]["value"]["time"][1:5] for c in e["claims"].get("P577", [])]
        return {"qid": qid, "label": lab, "tmdb": tm[:1], "years": sorted(set(dates))}
    except (TypeError, KeyError):
        return {"qid": qid}


DOM = json.load(open(DOMAINS, encoding="utf-8"))

if __name__ == "__main__":
    res = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "titles": []}
    b = BridgeClient()
    v, _ = b.call("version")
    res["bridge_version"] = v
    for title, year, imdb, aliases in TITLES:
        row = {"title": title, "year": year, "imdb": imdb, "wikidata": wikidata_check(imdb)}
        row["moviebox"] = probe_bridge(b, "moviebox", title, year, aliases); time.sleep(0.3)
        row["fourkhdhub"] = probe_bridge(b, "fourkhdhub", title, year, aliases); time.sleep(0.3)
        row["hdhub4u"] = probe_hdhub4u(title, year, aliases); time.sleep(0.4)
        row["moviesdrive"] = probe_moviesdrive(title, year, imdb, aliases); time.sleep(0.4)
        row["hindmoviez"] = probe_html_search(DOM.get("hindmoviez", ""), "/?s={q}", r'<h2 class="entry-title">\s*<a[^>]*>(.*?)</a>',
                                              title, year, aliases); time.sleep(0.4)
        row["uhdmovies"] = probe_html_search(DOM.get("UHDMovies", ""), "/?s={q}", r'<h1 class="sanket[^"]*">(.*?)</h1>|<h2 class="entry-title"[^>]*>(?:\s*<a[^>]*>)?(.*?)</',
                                             title, year, aliases); time.sleep(0.4)
        res["titles"].append(row)
        print(title, year, {k: row[k]["status"] for k in ("moviebox", "fourkhdhub", "hdhub4u", "moviesdrive", "hindmoviez", "uhdmovies")}, flush=True)
    b.close()
    res["requests"] = LOG
    json.dump(res, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
