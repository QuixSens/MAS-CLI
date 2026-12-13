"""Name lookups that survive an ISP's filter, for the whole process (the Android app).

Some ISPs answer a filter's block address for the sites and file hosts this app uses, or no address at all. The
MovieBox bridge (MovieBox-Tui src/net.rs), the hub-address probe (hubdomains.resolve) and the player (Net.kt) ask
public DNS over HTTPS then; `install()` gives every other Python request in the process the same: anime sources,
artwork, downloads. The system's answer is always asked first and used unless it is a known block address.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import threading
import time
import urllib.request

from .hubdomains import FILTER_ADDRESSES, UA

log = logging.getLogger("watchtracker.dns")

# By address: these must work when names do not (both certificates cover the address).
DOH = ("https://1.1.1.1/dns-query?name={}&type=A", "https://8.8.8.8/resolve?name={}&type=A")
KEEP_S, KEEP_NONE_S = 600.0, 60.0

_system = socket.getaddrinfo
_cache: dict[str, tuple[float, list[str]]] = {}
_lock = threading.Lock()


def blocked(address: str) -> bool:
    """A filter's address, also as an IPv6-only mobile network writes it (64:ff9b::/96)."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if ip.version == 6:
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        elif ip.ipv4_mapped:
            ip = ip.ipv4_mapped
    return str(ip) in FILTER_ADDRESSES


def _ask(url: str) -> list[str]:
    req = urllib.request.Request(url, headers={"Accept": "application/dns-json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=4) as r:
        data = json.loads(r.read(65536).decode("utf-8"))
    return [a["data"] for a in data.get("Answer") or [] if a.get("type") == 1 and not blocked(a.get("data") or "")]


def public_lookup(host: str) -> list[str]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(host)
    if hit is not None and now < hit[0]:
        return hit[1]
    found: list[str] = []
    for tpl in DOH:
        try:
            found = _ask(tpl.format(host))
            break                              # an answer, even "no such name", is an answer
        except (OSError, ValueError, KeyError, TypeError):
            continue
    else:
        return []                              # no network: ask again next time
    with _lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[host] = (now + (KEEP_S if found else KEEP_NONE_S), found)
    return found


def _is_name(host) -> bool:
    if not isinstance(host, str) or "." not in host or host.endswith(".local"):
        return False
    try:
        ipaddress.ip_address(host.split("%")[0])
        return False
    except ValueError:
        return True


def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):      # noqa: A002 - socket's own signature
    if isinstance(host, (bytes, bytearray)):
        host = host.decode("ascii", "replace")
    error = None
    try:
        out = _system(host, port, family, type, proto, flags)
        if not _is_name(host):
            return out
        good = [x for x in out if not blocked(x[4][0])]
        if good:
            return good
    except socket.gaierror as e:
        if not _is_name(host):
            raise
        error = e
    if family != socket.AF_INET6:
        ips = public_lookup(host.rstrip("."))
        if ips:
            log.info("%s: the network's DNS %s; using public DNS", host, "has no address" if error else "blocks it")
            return [x for ip in ips for x in _system(ip, port, 0, type, proto, 0)]
    raise error or socket.gaierror(socket.EAI_NONAME, "blocked by the network's DNS")


def install() -> None:
    socket.getaddrinfo = getaddrinfo
