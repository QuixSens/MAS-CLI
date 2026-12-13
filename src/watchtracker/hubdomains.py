"""Where the hub sites (4KHDHub, HDHub4u, MoviesDrive, Movies4u, DudeFilms, KMMovies, VegaMovies, RogMovies, ZinkMovies, CineVood) live now.

They move to a new domain every few weeks, and no single source keeps up:
  * 2026-11-06: every domain built into the bridge was dead.
  * 2026-12-08: phisher98's list still named new5.moviesdrive.cyou, whose every page answered "302 Found"
    to itself (the website said "error following redirect"), while the site had moved to new6.
  * KMMovies is in no list at all; its built-in kmmovies.autos now answers 301 -> kmmovies.casa.
  * The system DNS of some ISPs answers a filter's block address for these names (Airtel: 13.127.247.216),
    so a plain urllib probe sees a block page instead of the site. The bridge then asks public DNS
    (MovieBox-Tui src/net.rs); the probe here does the same, or it would judge the wrong server.

So each site's address is settled by checking candidates, not by trusting one list. In order:
the lists' entries (phisher98's, then SaurabhKaperwan's), the last address that worked, the bridge's
built-in default. A candidate counts when its home page answers 200 and names the site and its sitemap is not missing; a redirect to
another host of the same site is followed; a "newN." host that fails is followed by new(N+1..N+3).
Nothing that serves the site found: the last address that worked is kept, else the first list entry (a failing
probe from here does not prove the site down for the bridge).

An explicit MOVIEBOX_<SITE>_URL in the environment still wins (adapters.moviebox.child_env).
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

LISTS = (
    "https://raw.githubusercontent.com/phisher98/TVVVV/refs/heads/main/domains.json",
    "https://raw.githubusercontent.com/SaurabhKaperwan/Utils/refs/heads/main/urls.json",
)
# The same files from jsDelivr, for when GitHub's raw host does not answer (some ISPs block it).
MIRRORS = {
    LISTS[0]: "https://cdn.jsdelivr.net/gh/phisher98/TVVVV@main/domains.json",
    LISTS[1]: "https://cdn.jsdelivr.net/gh/SaurabhKaperwan/Utils@main/urls.json",
}
MAX_AGE_S = 12 * 3600
SUCCESSORS = 3
MAX_HOPS = 8                # 2026-12-12: zinkmovies.mobi -> .wtf -> .tattoo -> .beer -> new1.…beer -> new2.…tattoo

# variable -> (keys in the lists, word the host must contain: a list entry can't send the bridge elsewhere,
# the bridge's built-in address (patches/MovieBox-Tui--watchtracker.patch, hubsite SiteConfig / 4KHDHub))
SITES = {
    "MOVIEBOX_FOURKHDHUB_URL": (("4khdhub",), "4khdhub", "https://4khdhub.one/"),
    "MOVIEBOX_HDHUB4U_URL": (("HDHUB4u", "hdhub4u"), "hdhub4u", "https://new11.hdhub4u.cl/"),
    "MOVIEBOX_MOVIESDRIVE_URL": (("moviesdrive",), "moviesdrive", "https://new1.moviesdrive.cyou/"),
    "MOVIEBOX_MOVIES4U_URL": (("movies4u",), "movies4u", "https://new5.movies4u.garden/"),
    "MOVIEBOX_DUDEFILMS_URL": (("dudefilms",), "dudefilms", "https://new1.dudefilms.church/"),
    "MOVIEBOX_KMMOVIES_URL": (("kmmovies",), "kmmovies", "https://kmmovies.autos/"),
    "MOVIEBOX_VEGAMOVIES_URL": (("vegamovies",), "vegamovie", "https://vegamoviez.cv/"),   # vegamoviez.cv: a z
    "MOVIEBOX_ROGMOVIES_URL": (("rogmovies",), "rogmovies", "https://rogmovies.beauty/"),
    "MOVIEBOX_ZINKMOVIES_URL": (("zinkmovies",), "zinkmovies", "https://new2.zinkmovies.casa/"),
    "MOVIEBOX_CINEVOOD_URL": (("cinevood",), "cinevood", "https://cinevood.college/"),
}

# The file hosts the sites' posts link. They move too, and old posts keep the old domain (2026-12-12: hubcloud.art and
# .foo dead, the same files open on hubcloud.mov). The lists name the current one; it is taken as listed, unprobed:
# the bridge opens a file there AND where the post links it, so a wrong entry costs nothing.
FILE_HOSTS = {
    "MOVIEBOX_HUBCLOUD_URL": (("hubcloud",), "hubcloud", "https://hubcloud.mov/"),
    "MOVIEBOX_VCLOUD_URL": (("vcloud",), "vcloud", "https://vcloud.fit/"),
    "MOVIEBOX_GDFLIX_URL": (("gdflix",), "gdflix", "https://new11.gdflix.io/"),
}

# What ISP filters answer instead of the site (kept in step with MovieBox-Tui src/net.rs FILTER_ADDRESSES).
FILTER_ADDRESSES = {"13.127.247.216", "202.56.230.30", "49.44.79.236"}     # the last: Jio mobile
DOH = ("https://cloudflare-dns.com/dns-query?name={}&type=A", "https://dns.google/resolve?name={}&type=A")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def clean(value, word: str) -> str | None:
    """"https://host/" when `value` is a plain https URL whose host names the site, else None."""
    if not isinstance(value, str):
        return None
    try:
        u = urlsplit(value.strip())
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return None
    if u.scheme == "https" and word in host and port is None and not u.username and \
            re.fullmatch(r"[a-z0-9.-]+", host):
        return f"https://{host}/"
    return None


def from_list(raw) -> dict:
    """The usable entries of one domain list, as {MOVIEBOX_<SITE>_URL: "https://host/"}."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for var, (keys, word, _) in {**SITES, **FILE_HOSTS}.items():
        for k in (*keys, var):
            url = clean(raw.get(k), word)
            if url:
                out[var] = url
                break
    return out


def fetch_lists(timeout: float = 5.0) -> list[dict]:
    """Each list's usable entries ({} for one that could not be read), in LISTS order."""
    def one(url):
        for u in (url, MIRRORS.get(url)):
            if u is None:
                continue
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "watch-tracker"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return from_list(json.loads(resp.read(200_000).decode("utf-8")))
            except (OSError, ValueError, http.client.HTTPException):
                continue
        return {}
    with ThreadPoolExecutor(max_workers=len(LISTS)) as pool:
        return list(pool.map(one, LISTS))


# ------------------------------------------------------------------ probing (DNS as the bridge does it)

def _doh(host: str, timeout: float) -> list[str]:
    for tpl in DOH:
        try:
            req = urllib.request.Request(tpl.format(host), headers={"Accept": "application/dns-json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(65536).decode("utf-8"))
            ips = [a["data"] for a in data.get("Answer") or [] if a.get("type") == 1 and isinstance(a.get("data"), str)]
            if ips:
                return ips
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return []


def resolve(host: str, timeout: float = 5.0) -> list[str]:
    """IPv4 addresses of `host`: the system's answer unless it is a filter's (an ".rpz." alias or a known block
    address) or fails; then public DNS over HTTPS."""
    try:
        canonical, aliases, ips = socket.gethostbyname_ex(host)
        filtered = any(".rpz." in n.lower() for n in (canonical, *aliases)) or any(ip in FILTER_ADDRESSES for ip in ips)
        if ips and not filtered:
            return ips
    except OSError:
        pass
    return [ip for ip in _doh(host, timeout) if ip not in FILTER_ADDRESSES]


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to a given address, with the host name for SNI and certificate checks."""

    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def probe(url: str, timeout: float = 5.0):
    """(status, Location, start of the body) of one GET without following redirects; None when unreachable."""
    u = urlsplit(url)
    host = u.hostname or ""
    # Two rounds: a connection through these CDNs is dropped now and then (1 in 4 parallel runs on 2026-12-08),
    # and one dropped probe would make a working address look dead.
    for _ in range(2):
        for ip in resolve(host, timeout)[:2]:
            conn = _PinnedHTTPS(host, ip, timeout)
            try:
                conn.request("GET", u.path or "/", headers={"User-Agent": UA, "Accept": "text/html,*/*"})
                resp = conn.getresponse()
                body = resp.read(65536).decode("utf-8", "replace") if resp.status == 200 else ""
                return resp.status, resp.getheader("Location") or "", body
            except (OSError, http.client.HTTPException, ValueError):
                continue
            finally:
                conn.close()
    return None


# ------------------------------------------------------------------ settling

def serves(url: str, word: str, timeout: float, probe_fn=probe) -> str | None:
    """The address `url` ends at if that serves the site (redirects to the site's other hosts followed)."""
    seen = set()
    for _ in range(MAX_HOPS):
        if url in seen:
            return None                       # a loop (new5.moviesdrive.cyou -> itself)
        seen.add(url)
        got = probe_fn(url, timeout)
        if got is None:
            return None
        status, location, body = got
        if status == 200:
            return url if word in body.lower() and not _no_sitemap(url, timeout, probe_fn) else None
        if status in (301, 302, 303, 307, 308) and location:
            nxt = clean(urljoin(url, location), word)
            if nxt is None:
                return None                   # sent off the site (a parking page, google.com)
            url = nxt
            continue
        return None
    return None


def _no_sitemap(url: str, timeout: float, probe_fn) -> bool:
    """True when the address answers for sure that it has no sitemap: it is not the catalogue, whatever its home
    page says. The bridge indexes a hub site from /sitemap.xml (MovieBox-Tui hubsite/client.rs).

    2026-12-09: SaurabhKaperwan's list named 1vegamovies.shop for VegaMovies, a landing page that says "Vegamovies"
    and links to the site; its /sitemap.xml is a 404 and the bridge's index came out empty. Every real site answered
    200 or a redirect on its own host (to sitemap_index.xml / wp-sitemap.xml). An unreachable sitemap proves
    nothing (a dropped connection), so only a definite answer counts against the address.
    """
    # The bridge also reads sitemap_index.xml (Rank Math: ZinkMovies' sitemap.xml is a 404).
    for name in ("sitemap.xml", "sitemap_index.xml"):
        got = probe_fn(urljoin(url, name), timeout)
        if got is None:
            return False
        status, location, _ = got
        if status == 200:
            return False
        if status in (301, 302, 303, 307, 308) and location and                 urlsplit(urljoin(url, location)).hostname == urlsplit(url).hostname:
            return False
    return True


def _successors(url: str):
    m = re.fullmatch(r"https://new(\d+)\.([a-z0-9.-]+)/", url)
    if m:
        for n in range(int(m.group(1)) + 1, int(m.group(1)) + 1 + SUCCESSORS):
            yield f"https://new{n}.{m.group(2)}/"


def settle(var: str, candidates: list[str], timeout: float = 5.0, probe_fn=probe, keep: str | None = None) -> str | None:
    """The first candidate (then the first newN successor of one) that serves the site; else `keep` (the last address
    that worked), else the first candidate. Without `keep`, a minute of bad connection replaced a working address by
    whatever the lists named, for 12 hours."""
    word = SITES[var][1] if var in SITES else ""
    cands = list(dict.fromkeys(c for c in candidates if c))
    if not cands:
        return None
    for c in cands:
        hit = serves(c, word, timeout, probe_fn)
        if hit:
            return hit
    for c in cands:
        for s in _successors(c):
            if s not in cands:
                hit = serves(s, word, timeout, probe_fn)
                if hit:
                    return hit
    return keep or cands[0]


def settle_all(candidates: dict[str, list[str]], timeout: float = 5.0, probe_fn=probe, keep: dict | None = None) -> dict:
    """{var: address} for every site with candidates, checked in parallel."""
    items = [(v, c) for v, c in candidates.items() if c]
    if not items:
        return {}
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        found = pool.map(lambda vc: (vc[0], settle(vc[0], vc[1], timeout, probe_fn, (keep or {}).get(vc[0]))), items)
        return {v: u for v, u in found if u}


def file_hosts_from(lists: list[dict], last_good: dict) -> dict[str, str]:
    """Each file host's current address: the first list that names it, else the last one known, else the built-in."""
    return {var: next((x[var] for x in [*lists, last_good] if x.get(var)), default)
            for var, (_, _, default) in FILE_HOSTS.items()}


def candidates_from(lists: list[dict], last_good: dict) -> dict[str, list[str]]:
    """Each site's candidates in trust order: the lists, the last address that worked, the built-in one."""
    out = {}
    for var, (_, word, default) in SITES.items():
        out[var] = [x for x in [*(lst.get(var) for lst in lists), clean(last_good.get(var), word), default] if x]
    return out
