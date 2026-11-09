"""D-pad check of the website's TV layout (work package U), in headless Microsoft Edge, against the REAL backend.

  vendor\\python\\python.exe -s -E tests\\web\\tv_nav_check.py --out <folder> [--dist web\\dist] [--only home,discover,...]
  vendor\\python\\python.exe -s -E tests\\web\\tv_nav_check.py --desktop <folder> [--dist <dir>]    # 1366x768 screenshots, no TV
  vendor\\python\\python.exe -s -E tests\\web\\tv_nav_check.py --compare <folderA> <folderB>        # pixel diff of two --desktop runs

TV run: a scratch tracker (seeded history in tmp\\tests\\..., never data\\), the real WebApp under uvicorn on a free
port (NOT 47615), anime-sh's real container with the offline AniList / provider fakes of tests.web.anime_fakes, and the
real MovieBox bridge reading the offline catalog of tests.web.video_fakes. Edge is driven over CDP with a stdlib
websocket client: viewport 960x540 at deviceScaleFactor 2, key events through Input.dispatchKeyEvent (arrows, Enter,
Escape), text through Input.insertText. After every key press the focused element is recorded and checked:

  * focus is never on <body>                       * the focused element is fully inside the viewport (and below the bar)
  * an arrow moves focus (or scrolls) unless nothing focusable lies that way (independent oracle)
  * the focused element shows a ring / highlight   * no horizontal page scroll
  * Enter on a card navigates; Back (history.back()) returns with focus on the same card
  * a dialog traps focus, Escape closes it, focus returns to the opener
Screenshots (1920x1080 device px) and report.json go to --out.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "envs" / "anime-sh", ROOT / "envs" / "web-test", ROOT / "envs" / "web", ROOT / "src", ROOT):
    sys.path.insert(0, str(_p))

FIXED_T0 = 1_794_000_000_000   # seed time for --desktop runs (identical history in the before and after runs)


# ====================================================================== CDP over a stdlib websocket

class WS:
    def __init__(self, url: str):
        u = urllib.parse.urlparse(url)
        self.s = socket.create_connection((u.hostname, u.port), timeout=60)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("websocket handshake")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise RuntimeError(f"websocket refused: {head!r}")
        self.buf = rest

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(1 << 20)
            if not chunk:
                raise EOFError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text: str):
        data = text.encode()
        n = len(data)
        hdr = bytearray([0x81])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        self.s.sendall(bytes(hdr) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> str:
        msg = b""
        while True:
            b1, b2 = self._read(2)
            fin, op, n = b1 & 0x80, b1 & 0xF, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            if op == 8:
                raise EOFError("websocket closed by peer")
            if op in (0, 1, 2):
                msg += payload
                if fin:
                    return msg.decode()

    def close(self):
        with contextlib.suppress(OSError):
            self.s.close()


class CDP:
    def __init__(self, ws_url: str):
        self.ws = WS(ws_url)
        self.n = 0
        self.errors: list[str] = []

    def call(self, method: str, **params):
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if msg.get("method") == "Runtime.exceptionThrown":
                d = msg["params"]["exceptionDetails"]
                self.errors.append(d.get("exception", {}).get("description") or d.get("text", "?"))

    def ev(self, expr: str):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"js: {r['exceptionDetails'].get('exception', {}).get('description', r['exceptionDetails'])}")
        return r["result"].get("value")


KEYS = {"ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40, "Enter": 13, "Escape": 27}

PROBE = r"""(() => {
  const a = document.activeElement, r = a.getBoundingClientRect();
  const top = document.querySelector('.tv-top'); const tb = top ? top.getBoundingClientRect().bottom : 0;
  const ringEls = [a, a.querySelector('.art'), a.closest('.art'), a.closest('.row'), a.closest('.search-box'), a.closest('.toggle')].filter(Boolean);
  const ring = ringEls.some(e => { const c = getComputedStyle(e); return (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) > 0) || c.boxShadow !== 'none'; });
  const cs = getComputedStyle(a);
  return {body: a === document.body || a === document.documentElement, tag: a.tagName, id: a.id, cls: String(a.className).slice(0, 40),
    text: String(a.innerText || a.value || a.getAttribute('aria-label') || a.placeholder || '').replace(/\s+/g, ' ').trim().slice(0, 70),
    href: a.getAttribute('href'), rect: [r.left, r.top, r.right, r.bottom].map(Math.round), vw: innerWidth, vh: innerHeight, topbar: Math.round(tb),
    scrollY: Math.round(scrollY), hash: location.hash, dialog: !!document.querySelector('dialog[open]'), inDialog: !!a.closest('dialog'),
    hscroll: document.documentElement.scrollWidth > innerWidth + 1, ring, fs: parseFloat(cs.fontSize), checked: !!a.checked, inTop: !!a.closest('.tv-top'),
    typing: (a.tagName === 'INPUT' && !['checkbox', 'radio', 'button'].includes(a.type)) || a.tagName === 'TEXTAREA',
    caret: (a.selectionStart === undefined) ? null : a.selectionStart};
})()"""

ORACLE = r"""((dir) => {
  const a = document.activeElement, c = a.getBoundingClientRect();
  const root = document.querySelector('dialog[open]') || document;
  return [...root.querySelectorAll('a[href],button,input,select,textarea,summary,[tabindex]')].some(e => {
    if (e === a || a.contains(e) || e.contains(a) || e.tabIndex < 0 || e.disabled || e.type === 'hidden' || (e.tagName === 'A' && e.target === '_blank') || e.closest('.toasts')) return false;
    if (!e.checkVisibility({checkVisibilityCSS: true})) return false;
    const r = e.getBoundingClientRect(); if (!r.width || !r.height) return false;
    if (dir === 'ArrowDown') return r.top >= c.bottom - 3;
    if (dir === 'ArrowUp') return r.bottom <= c.top + 3;
    const vo = Math.min(c.bottom, r.bottom) - Math.max(c.top, r.top);
    if (vo <= Math.min(c.height, r.height) * 0.2) return false;
    return dir === 'ArrowRight' ? r.left >= c.right - 3 : r.right <= c.left + 3;
  });
})"""

SMALL_TEXT = r"""(() => {
  let min = 99, n = 0, sample = null;
  for (const el of document.querySelectorAll('body *')) {
    if (!el.checkVisibility()) continue;
    const own = [...el.childNodes].some(t => t.nodeType === 3 && t.textContent.trim().length > 1);
    if (!own) continue;
    const fs = parseFloat(getComputedStyle(el).fontSize);
    if (fs < min) min = fs;
    if (fs < 14.5) { n++; sample = sample || (el.tagName + '.' + String(el.className).slice(0, 30) + ' ' + fs + 'px "' + el.textContent.trim().slice(0, 30) + '"'); }
  }
  return {min, n, sample};
})()"""


# ====================================================================== the rig: scratch tracker + real website + Edge

class Rig:
    def __init__(self, dist: Path, fixed: bool = False):
        from tests.helpers import TrackerEnv
        self.dist = dist
        self.fixed = fixed
        self.env = TrackerEnv("tvnav")
        assert "tmp" in self.env.paths.data.parts, "scratch data folder expected"
        self.port = _free_port()
        self.debug = _free_port()
        self.server = None
        self.edge: subprocess.Popen | None = None
        self.cdp: CDP | None = None

    # ------------------------------------------------------------ data
    def seed(self):
        from tests.helpers import MEDIA, make_media
        from tests.unit.test_ingest import Spool
        from tests.web.common import dead
        from watchtracker.ingest import Ingestor
        env = self.env
        env.ingestor = Ingestor(env.conn, env.paths, env.cfg, alive=dead, crash_grace_ms=0)
        t0 = FIXED_T0 if self.fixed else int(time.time() * 1000) - 3 * 3_600_000
        clip = str(make_media("clip.mkv", 30))
        sp = Spool(env, launcher="cli", t0=t0)
        for path, dur, stop in ((clip, 30.0, 21.3), (str(MEDIA / "Short Clip (2020).mkv"), 100.0, 45.0),
                                (str(MEDIA / "The Test Movie (2021).mkv"), 100.0, 100.0), (str(MEDIA / "Hundred Seconds (2022).mkv"), 100.0, 52.0)):
            s = sp.session(path, dur=dur)
            sp.play(s, 0, stop, dur=dur)
            sp.end(s, "quit", stop, dur)
            sp.advance(600_000)
        sp.bye()
        sa = _Spool(env, t0 + 7_200_000)
        for aid, ep, title, stop in ((9001, 1, "Alpha Test Show", 300.0), (9001, 2, "Alpha Test Show", 1400.0), (9002, 1, "Beta Test Show", 120.0)):
            s = sa.session(f"http://127.0.0.1:1/{aid}-{ep}.m3u8", dur=1400.0, ident={"src": "anime-sh", "anilist": aid, "episode": ep, "title": title})
            sa.play(s, 0, stop, dur=1400.0)
            sa.end(s, "quit", stop, 1400.0)
            sa.advance(300_000)
        sa.bye()
        env.ingest()

    def start_site(self):
        import uvicorn
        from tests.web.anime_fakes import anilist_transport, container_factory
        from tests.web.common import OFFLINE_METADATA
        from tests.web.video_fakes import FakeCdn, write_catalog
        from watchweb.app import WebApp
        env = self.env
        os.environ.update(env.env(WATCHTRACKER_DATA_DIR=env.paths.data))
        shows = {9001: "Alpha Test Show", 9002: "Beta Test Show"}
        self.cdn = FakeCdn(ROOT / "tests" / "media" / "cdn")
        catalog = write_catalog(env.dir / "catalog.json", self.cdn)

        class StubHls:                     # nothing is played here: anime-sh only needs the object
            base = "http://127.0.0.1:1"

            def url(self, aid, n):
                return f"{self.base}/ep{int(n)}/index.m3u8"
        bridge_env = {"MOVIEBOX_BRIDGE_TEST_OPS": "1", "WATCHWEB_TEST_IPC": "1", "MOVIEBOX_CACHE_DIR": str(env.dir / "cache-moviebox"),
                      "MOVIEBOX_BRIDGE_TEST_CATALOG": str(catalog)}
        self.app = WebApp(env.paths, env.cfg, frontend_dir=self.dist, start_daemon=False, port=self.port,
                          video_bridge_env=bridge_env, anime_container_factory=container_factory(StubHls(), shows),
                          anilist_transport=_offline_unknown(anilist_transport(shows)), web_cache=env.dir / "cache-web", **OFFLINE_METADATA)
        cfg = uvicorn.Config(self.app.asgi, host="127.0.0.1", port=self.port, lifespan="on", log_level="warning", access_log=False)
        self.server = uvicorn.Server(cfg)
        self.server.install_signal_handlers = lambda: None
        threading.Thread(target=self.server.run, daemon=True).start()
        for _ in range(100):
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            time.sleep(0.1)

    def start_browser(self, width: int, height: int, dsf: int, ua: str | None = None):
        from watchweb import launcher
        edge = launcher.find_edge()
        prof = self.env.dir / "edge"
        prof.mkdir(exist_ok=True)
        self.edge = subprocess.Popen(
            [str(edge), "--headless=new", f"--remote-debugging-port={self.debug}", "--remote-allow-origins=*", f"--user-data-dir={prof}",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--hide-scrollbars", "--mute-audio", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "TMP": str(self.env.dir), "TEMP": str(self.env.dir)})
        url = None
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.debug}/json/list", timeout=2))
                url = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.2)
        assert url, "Edge did not start"
        self.cdp = c = CDP(url)
        for d in ("Page", "Runtime"):
            c.call(f"{d}.enable")
        c.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=dsf, mobile=False)
        c.call("Emulation.setFocusEmulationEnabled", enabled=True)
        if ua:
            c.call("Emulation.setUserAgentOverride", userAgent=ua)
        if self.fixed:
            fixed = FIXED_T0 + 3 * 3_600_000 + 1_800_000
            c.call("Page.addScriptToEvaluateOnNewDocument", source=(
                "(()=>{const F=%d,D=Date;class X extends D{constructor(...a){a.length?super(...a):super(F)}static now(){return F}};window.Date=X;})();" % fixed))
        # sign in the way the launcher does: a one-time token redeemed at /launch sets the session cookie
        token = self.app.sessions.new_launch_token()
        self.navigate(f"http://127.0.0.1:{self.port}/launch?t={token}")

    def navigate(self, url: str, wait: float = 1.0):
        self.cdp.call("Page.navigate", url=url)
        for _ in range(100):
            if self.cdp.ev("document.readyState") == "complete":
                break
            time.sleep(0.1)
        time.sleep(wait)

    def shot(self, path: Path):
        r = self.cdp.call("Page.captureScreenshot", format="png")
        path.write_bytes(base64.b64decode(r["data"]))

    def stop(self):
        with contextlib.suppress(Exception):
            if self.cdp:
                self.cdp.call("Browser.close")
        if self.edge:
            with contextlib.suppress(Exception):
                self.edge.wait(10)
            if self.edge.poll() is None:
                self.edge.kill()
        if self.server:
            self.server.should_exit = True
            time.sleep(1.0)
        with contextlib.suppress(Exception):
            self.env.conn.close()


def _offline_unknown(base):
    """The AniList fake answers the operations the old pages use; the rest (info) fail like an offline AniList."""
    from watchweb.anilist import AniListError

    def transport(payload):
        try:
            return base(payload)
        except AssertionError:
            raise AniListError("offline (tv_nav_check)")
    return transport


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    assert p != 47615
    return p


class _Spool:
    """anime-sh sessions (tests.unit.test_ingest.Spool with the anime-sh source)."""

    def __new__(cls, env, t0):
        from tests.unit.test_ingest import Spool
        return Spool(env, src="anime-sh", launcher="anime-sh", t0=t0)


# ====================================================================== the checker

class Check:
    def __init__(self, rig: Rig, out: Path):
        self.rig, self.c, self.out = rig, rig.cdp, out
        self.steps: list[dict] = []
        self.fails: list[str] = []
        self.notes: list[str] = []
        self.scene = ""
        self.shots = 0
        self.keys = 0
        self.prev: dict | None = None

    # ------------------------------------------------------------ primitives
    def fail(self, msg: str):
        full = f"[{self.scene}] {msg}"
        self.fails.append(full)
        print("  FAIL", full)

    def ok(self, cond: bool, msg: str):
        if not cond:
            self.fail(msg)
        return cond

    def probe(self) -> dict:
        return self.c.ev(PROBE)

    def settle(self, extra: float = 0.0):
        last = None
        time.sleep(0.12 + extra)
        for _ in range(12):
            y = self.c.ev("scrollY")
            if y == last:
                return
            last = y
            time.sleep(0.12)

    def shot(self, name: str):
        self.shots += 1
        self.rig.shot(self.out / f"{self.shots:03d}-{self.scene}-{name}.png")

    def press(self, key: str, *, text: str | None = None, settle: float = 0.0) -> dict:
        before = self.probe()
        vk = KEYS[key]
        for t in ("keyDown", "keyUp"):
            p = {"type": t, "key": key, "code": key, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
            if key == "Enter" and t == "keyDown":
                p["text"] = "\r"
            self.c.call("Input.dispatchKeyEvent", **p)
        self.keys += 1
        self.settle(settle)
        st = self.probe()
        st["key"] = key
        st["moved"] = (st["rect"], st["text"], st["scrollY"], st["hash"]) != (before["rect"], before["text"], before["scrollY"], before["hash"])
        st["focus_moved"] = (st["rect"], st["text"]) != (before["rect"], before["text"])
        self.steps.append({"scene": self.scene, **{k: st[k] for k in ("key", "tag", "text", "rect", "scrollY", "hash", "moved")}})
        self.check(st, before, key)
        self.prev = st
        return st

    def check(self, st: dict, before: dict, key: str):
        what = f"after {key} on '{before['text']}' -> '{st['text']}' {st['tag']}"
        self.ok(not st["body"], f"focus fell to <body> {what}")
        if not st["body"]:
            x0, y0, x1, y1 = st["rect"]
            tall = (y1 - y0) > st["vh"] - st["topbar"] - 30
            inside = x0 >= -1 and x1 <= st["vw"] + 1 and y1 <= st["vh"] + 1 and (st["inTop"] or y0 >= st["topbar"] - 1 or tall)
            self.ok(inside, f"focused element not fully inside the viewport {what}: rect={st['rect']} topbar={st['topbar']}")
            self.ok(st["ring"], f"no visible focus ring {what}")
        self.ok(not st["hscroll"], f"horizontal page scroll {what}")
        if key.startswith("Arrow") and not st["moved"] and not (st["typing"] and key in ("ArrowLeft", "ArrowRight") and before["caret"] != st["caret"]):
            if self.c.ev(f"{ORACLE}('{key}')"):
                self.fail(f"stuck: nothing happened on {key} although a focusable lies that way ({what})")

    def pilot(self, target_js: str, max_steps: int = 80, label: str = "") -> bool:
        """Press the D-pad towards `target_js` (an expression returning an element or null) like a person would."""
        for i in range(max_steps):
            r = self.c.ev(f"""(() => {{ const t = ({target_js}); if (!t) return null; const a = document.activeElement;
                if (a === t || t.contains(a) && a !== document.body) return 'here';
                const b = t.getBoundingClientRect(), c = a.getBoundingClientRect();
                return [b.left + b.width / 2 - (c.left + c.width / 2), b.top + b.height / 2 - (c.top + c.height / 2), b.bottom < 0 || b.top > innerHeight]; }})()""")
            if r is None:
                time.sleep(0.2)
                if i > 6:
                    self.fail(f"target not on the page: {label or target_js}")
                    return False
                continue
            if r == "here":
                return True
            dx, dy, off = r
            order = (["ArrowDown" if dy > 0 else "ArrowUp"] + ["ArrowRight" if dx > 0 else "ArrowLeft"]) if abs(dy) >= abs(dx) * 0.6 or off \
                else (["ArrowRight" if dx > 0 else "ArrowLeft"] + ["ArrowDown" if dy > 0 else "ArrowUp"])
            st = self.press(order[0])
            if not st["moved"]:
                st = self.press(order[1])
                if not st["moved"] and abs(dy) < 1 and abs(dx) < 1:
                    break
        ok = self.c.ev(f"(() => {{ const t = ({target_js}); const a = document.activeElement; return !!t && (a === t || t.contains(a)); }})()")
        self.ok(ok, f"could not reach {label or target_js} with the D-pad")
        return bool(ok)

    def wait_for(self, expr: str, timeout: float = 15.0, what: str = "") -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.c.ev(f"!!({expr})"):
                return True
            time.sleep(0.2)
        self.fail(f"timed out waiting for {what or expr}")
        return False

    def goto(self, hash_: str, wait: str = "document.querySelector('main.content *')", settle: float = 0.6):
        self.c.ev(f"location.hash = {json.dumps(hash_)}")
        time.sleep(0.3)
        self.wait_for(wait, 10, f"content of {hash_}")
        time.sleep(settle)
        if self.probe()["inTop"]:                   # opened from the bar: focus stays on the tab, Down enters the page
            self.press("ArrowDown")

    def focus_ok(self, what: str) -> dict:
        st = self.probe()
        self.ok(not st["body"], f"no focus on {what}")
        return st

    def sweep(self, rows: int = 25, strict: bool = True):
        """Down with a Right fan-out per row: every visible control of a short page should be reached."""
        seen = 0
        for _ in range(rows):
            self.c.ev("document.activeElement.dataset.vis = 1")
            for _ in range(8):
                st = self.press("ArrowRight")
                if not st["focus_moved"]:
                    break
                self.c.ev("document.activeElement.dataset.vis = 1")
            for _ in range(8):
                st = self.press("ArrowLeft")
                if not st["focus_moved"]:
                    break
            st = self.press("ArrowDown")
            seen += 1
            if not st["moved"]:
                break
        missed = self.c.ev("""[...document.querySelectorAll('main.content a[href],main.content button,main.content input,main.content select,main.content summary,main.content textarea')]
            .filter(e => e.checkVisibility({checkVisibilityCSS: true}) && !e.disabled && !e.dataset.vis && !(e.tagName === 'A' && e.target === '_blank') && e.tabIndex >= 0
              && e.getBoundingClientRect().width > 0).map(e => e.tagName + ':' + (e.innerText || e.getAttribute('aria-label') || e.placeholder || '').trim().slice(0, 30))""")
        if missed:
            (self.fail if strict else self.notes.append)(f"[{self.scene}] controls not reached by the sweep ({len(missed)}): {missed[:8]}")
        self.c.ev("document.querySelectorAll('[data-vis]').forEach(e => delete e.dataset.vis)")

    def text_scan(self):
        r = self.c.ev(SMALL_TEXT)
        self.notes.append(f"[{self.scene}] smallest visible text {r['min']}px; below 14.5px: {r['n']}" + (f" e.g. {r['sample']}" if r["n"] else ""))
        if r["n"]:
            self.fail(f"text below 14.5px CSS on screen: {r['sample']}")


# ====================================================================== scenarios (TV)

def s_nav_bar(t: Check):
    t.scene = "navbar"
    t.goto("#/home")
    t.shot("start")
    st = t.focus_ok("Home after load")
    t.ok(not st["inTop"], "initial focus should be in the page, not the bar")
    # Up until the bar, Right through every item, Down back into the page
    while not t.probe()["inTop"]:
        if not t.press("ArrowUp")["moved"]:
            break
    t.ok(t.probe()["inTop"], "Up from Home content should reach the nav bar")
    while t.press("ArrowLeft")["focus_moved"]:
        pass
    labels = []
    for _ in range(12):
        labels.append(t.probe()["text"])
        if not t.press("ArrowRight")["focus_moved"]:
            break
    t.notes.append(f"[navbar] items left to right: {labels}")
    t.ok({"Home", "Movies & Series", "Anime", "Continue", "Watchlist", "History", "Search", "Settings"} <= set(labels), f"nav items missing: {labels}")
    t.ok("Local" not in labels, "Local Media must be hidden on the TV (no features.local)")
    t.shot("bar-last")
    t.pilot("[...document.querySelectorAll('.tv-nav a')].find(a => a.textContent.trim() === 'History')", label="History in the bar")
    t.press("Enter", settle=0.5)
    t.ok(t.probe()["hash"] == "#/history", "Enter on History in the bar should open #/history")
    t.wait_for("document.querySelector('main.content *')")
    time.sleep(0.6)
    t.focus_ok("History after nav")
    t.shot("history-from-bar")


def s_home(t: Check):
    t.scene = "home"
    t.goto("#/home")
    t.shot("landing")
    t.text_scan()
    t.sweep(rows=14, strict=False)
    t.shot("after-sweep")
    # open a title from a rail: a poster/landscape card link, then Back with focus restored
    target = "[...document.querySelectorAll('main.content a.card[href], main.content a.anime-card[href]')][0]"
    if t.c.ev(f"!!({target})"):
        t.pilot(target, label="first card")
        sig = t.probe()
        t.shot("card-focused")
        t.press("Enter", settle=0.8)
        after = t.probe()
        t.ok(after["hash"] != sig["hash"], "Enter on a card should navigate")
        t.shot("card-opened")
        t.focus_ok("the page a card opened")
        t.c.ev("history.back()")
        time.sleep(1.2)
        for _ in range(40):                       # the card may arrive late (the MovieBox rail loads after the page)
            back = t.probe()
            if back["text"] == sig["text"]:
                break
            time.sleep(0.25)
        back = t.probe()
        t.ok(back["hash"] == "#/home", f"history.back() should return to #/home, got {back['hash']}")
        t.ok(not back["body"] and back["text"] == sig["text"], f"Back should restore focus to '{sig['text']}', got '{back['text']}'")
        t.shot("after-back")
    else:
        t.notes.append("[home] no card on Home to open")
    # the Continue hero's Play button is the first stop
    t.goto("#/home")
    st = t.probe()
    t.ok(not st["body"] and not st["inTop"], f"first Home stop should be in the page, got '{st['text']}'")


def s_discover(t: Check):
    t.scene = "discover"
    t.goto("#/discover", "document.querySelector('.grid-anime .anime-card')")
    t.shot("landing")
    t.text_scan()
    t.sweep(rows=10, strict=False)
    # search field: reach it, type through the (fake) Android keyboard path, results, a title
    t.pilot("document.querySelector('main.content .search-box input')", label="Discover search field")
    t.shot("search-focused")
    t.c.call("Input.insertText", text="lantern")
    time.sleep(1.0)
    t.wait_for("[...document.querySelectorAll('main.content .anime-card .card-title')].some(e => /Lantern/.test(e.textContent))", 20, "Lantern Street result")
    t.ok(t.probe()["tag"] == "INPUT", "typing must keep focus in the field")
    before = t.probe()
    st = t.press("ArrowLeft")
    t.ok(st["tag"] == "INPUT" and st["caret"] == before["caret"] - 1, f"ArrowLeft in a field moves the caret (caret {before['caret']} -> {st['caret']})")
    st = t.press("ArrowDown")
    t.ok(st["tag"] != "INPUT", "ArrowDown leaves the field")
    t.shot("results")
    card = "[...document.querySelectorAll('main.content a.anime-card')].find(a => /Lantern/.test(a.textContent))"
    t.pilot(card, label="Lantern Street card")
    t.press("Enter", settle=0.8)
    t.ok(t.probe()["hash"].startswith("#/title"), "Enter on a result should open the title page")
    t.wait_for("document.querySelector('.episodes .ep')", 20, "episode grid")
    time.sleep(0.8)
    t.focus_ok("title page")
    t.shot("title-landing")
    t.text_scan()
    t.ok(not t.c.ev("[...document.querySelectorAll('main.content button')].some(b => /Download/.test(b.textContent))"), "Download must be hidden on the TV")
    t.ok(not t.c.ev("[...document.querySelectorAll('main.content button')].some(b => /Inspect/.test(b.textContent))"), "Inspect must be hidden on the TV")
    # episode 2 -> releases -> pick a release (never Play)
    t.pilot("[...document.querySelectorAll('.episodes .ep')].find(b => b.querySelector('.ep-num').textContent === '2')", label="episode 2")
    t.shot("episode-focused")
    t.press("Enter", settle=0.8)
    t.ok("e=s1e2" in t.probe()["hash"], f"Enter on episode 2 should select it (hash {t.probe()['hash']})")
    t.wait_for("document.querySelector('.row.release input[type=radio]')", 25, "release rows")
    time.sleep(0.6)
    t.shot("releases")
    t.pilot("document.querySelector('.row.release input[type=radio]')", label="a release row")
    t.shot("release-focused")
    t.press("Enter", settle=0.4)
    t.ok(t.probe()["checked"], "Enter on a release row selects it")
    # subtitles / season selects are focusable
    t.pilot("document.querySelector('#season')", label="season select")
    t.shot("season-select")
    t.ok(t.probe()["tag"] == "SELECT", "season select reachable")
    # Enter calls select.showPicker() (the native picker in the Android WebView); headless Edge would leave the popup
    # open and swallow the next keys, so only check that the call is available and allowed here.
    t.ok(t.c.ev("typeof document.activeElement.showPicker === 'function'"), "select.showPicker() available for OK on a select")
    # the hero actions row
    t.pilot("[...document.querySelectorAll('.hero-actions .btn.primary')][0]", label="Play button")
    t.shot("play-focused")
    t.ok(not t.probe()["body"], "Play button focused")
    t.sweep(rows=16, strict=False)
    # Back -> the discover results
    t.c.ev("history.back()")
    time.sleep(1.2)
    b = t.probe()
    t.ok(b["hash"].startswith("#/discover"), f"Back from the title returns to Discover, got {b['hash']}")
    t.ok(not b["body"], "focus after Back to Discover")
    t.shot("back-to-results")


def s_anime(t: Check):
    t.scene = "anime"
    t.goto("#/anime", "document.querySelector('.anime-card')")
    t.shot("landing")
    t.text_scan()
    target = "[...document.querySelectorAll('main.content a.anime-card')].find(a => /Alpha/.test(a.textContent))"
    t.wait_for(target, 15, "Alpha Test Show card")
    t.pilot(target, label="Alpha Test Show")
    t.shot("card-focused")
    t.press("Enter", settle=0.8)
    t.ok(t.probe()["hash"].startswith("#/anime/9001"), f"Enter opens the show page, got {t.probe()['hash']}")
    t.wait_for("document.querySelector('.episodes .ep')", 25, "episode grid")
    time.sleep(1.0)
    t.shot("show")
    t.text_scan()
    t.pilot("[...document.querySelectorAll('.segmented button')].find(b => b.textContent === 'Dub')", label="Dub button")
    t.press("Enter", settle=0.8)
    t.ok("audio=dub" in t.probe()["hash"], "Enter on Dub switches the audio")
    t.shot("dub")
    t.pilot("document.querySelector('#src')", label="source select")
    t.ok(t.probe()["tag"] == "SELECT", "source select reachable")
    t.pilot("document.querySelector('.episodes .ep')", label="first episode")
    t.shot("episode-focused")
    t.sweep(rows=12, strict=False)


def s_history(t: Check):
    t.scene = "history"
    t.goto("#/history", "document.querySelector('.row .row-actions button')")
    t.shot("landing")
    t.text_scan()
    # Remove -> dialog -> Cancel by button, by Escape; then confirm and watch the list reload
    btn = "[...document.querySelectorAll('main.content .row-actions button')].find(b => /Remove/.test(b.textContent))"
    t.pilot(btn, label="a Remove button")
    opener = t.probe()
    t.shot("remove-focused")
    t.press("Enter", settle=0.5)
    d = t.probe()
    t.ok(d["dialog"] and d["inDialog"], "Enter on Remove should open the dialog with focus inside it")
    t.shot("dialog")
    for key in ("ArrowRight", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowLeft", "ArrowUp", "ArrowDown"):
        st = t.press(key)
        t.ok(st["inDialog"], f"focus escaped the dialog on {key}")
    t.pilot("document.querySelector('dialog[open] .dialog-actions button')", label="Cancel")
    st = t.press("Enter", settle=0.5)
    t.ok(not st["dialog"], "Enter on Cancel closes the dialog")
    t.ok(not st["body"] and st["text"] == opener["text"], f"focus returns to the opener after Cancel ('{opener['text']}' vs '{st['text']}')")
    t.press("Enter", settle=0.5)
    st = t.press("Escape", settle=0.5)
    t.ok(not st["dialog"], "Escape closes the dialog")
    t.ok(not st["body"] and st["text"] == opener["text"], f"focus returns to the opener after Escape ('{st['text']}')")
    rows_before = t.c.ev("document.querySelectorAll('main.content .row .row-actions').length")
    t.press("Enter", settle=0.5)
    t.press("ArrowRight")
    t.shot("dialog-confirm-focused")
    t.press("Enter", settle=1.2)
    time.sleep(1.0)
    rows_after = t.c.ev("document.querySelectorAll('main.content .row .row-actions').length")
    t.focus_ok("after a removal reloaded the list")
    t.ok(rows_after <= rows_before, f"list after removal ({rows_before} -> {rows_after})")
    t.shot("after-remove")
    # Sessions view
    t.pilot("[...document.querySelectorAll('.segmented button')].find(b => b.textContent === 'Sessions')", label="Sessions toggle")
    t.press("Enter", settle=0.8)
    t.wait_for("document.querySelector('main.content .table')", 10, "sessions table")
    t.shot("sessions")
    t.focus_ok("sessions view")
    t.sweep(rows=10, strict=False)


def s_search(t: Check):
    t.scene = "search"
    t.goto("#/search")
    t.shot("landing")
    st = t.focus_ok("Search page")
    t.pilot("document.querySelector('main.content .search-box input')", label="search field")
    t.c.call("Input.insertText", text="alpha")
    time.sleep(1.2)
    t.wait_for("document.querySelector('.search-results a')", 10, "search results")
    t.shot("results")
    st = t.press("ArrowDown")
    t.ok(st["tag"] == "A" and st["inDialog"] is False, f"ArrowDown from the field enters the results, on {st['tag']}")
    t.shot("result-focused")
    t.press("Enter", settle=0.8)
    t.ok(t.probe()["hash"] not in ("#/search", ""), "Enter on a result opens it")
    t.shot("result-opened")
    t.focus_ok("page opened from search")


def s_lists(t: Check):
    for page, wait in (("continue", "document.querySelector('main.content .card, main.content .state')"), ("watchlist", "document.querySelector('main.content h1')"),
                       ("stats", "document.querySelector('main.content h1')"), ("settings", "document.querySelector('main.content h1')")):
        t.scene = page
        t.goto(f"#/{page}", wait)
        t.shot("landing")
        t.text_scan()
        t.focus_ok(page)
        t.sweep(rows=12, strict=False)
        t.shot("end")
    # watchlist: add by typing, then remove flow lives on its page
    t.scene = "watchlist-add"
    t.goto("#/watchlist")
    inp = "document.querySelector('main.content form input')"
    if t.c.ev(f"!!({inp})"):
        t.pilot(inp, label="watchlist title field")
        t.c.call("Input.insertText", text="Some Future Film")
        t.pilot("[...document.querySelectorAll('main.content form button')].find(b => /Add/.test(b.textContent))", label="Add button")
        t.press("Enter", settle=1.0)
        t.shot("added")
        t.focus_ok("after adding")


def s_tv_class(t: Check):
    t.scene = "mode"
    t.ok(t.c.ev("document.documentElement.classList.contains('tv')"), "html.tv must be set with ?tv=1")
    t.ok(t.c.ev("localStorage.getItem('wt.tv')") == "1", "?tv=1 must be remembered in localStorage")
    t.ok(t.c.ev("!document.querySelector('.sidebar')"), "no sidebar on the TV")
    t.ok(t.c.ev("document.querySelector('.tv-nav') !== null"), "top bar present")


SCENES = {"nav": s_nav_bar, "home": s_home, "discover": s_discover, "anime": s_anime, "history": s_history, "search": s_search, "lists": s_lists}


def run_tv(args):
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(Path(args.dist).resolve())
    try:
        rig.seed()
        rig.start_site()
        rig.start_browser(960, 540, 2, ua="Mozilla/5.0 (Linux; Android 12; BRAVIA 4K VH22) AppleWebKit/537.36 Chrome/156.0 Mobile Safari/537.36 WatchTrackerTV/1.0" if args.ua else None)
        rig.navigate(f"http://127.0.0.1:{rig.port}/" + ("" if args.ua else "?tv=1") + "#/home", wait=2.0)
        t = Check(rig, out)
        s_tv_class(t)
        wanted = args.only.split(",") if args.only else list(SCENES)
        for name in wanted:
            print("==", name)
            try:
                SCENES[name](t)
            except Exception as e:  # a crashed scene is a failure, the rest still runs
                t.fail(f"scene crashed: {type(e).__name__}: {e}")
                with contextlib.suppress(Exception):
                    t.shot("crash")
        errs = rig.cdp.errors
        t.ok(not errs, f"uncaught page errors: {errs[:3]}")
        report = {"keys_pressed": t.keys, "screenshots": t.shots, "failures": t.fails, "notes": t.notes,
                  "steps": t.steps}
        (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(f"\n{t.keys} key presses, {t.shots} screenshots, {len(t.fails)} failures")
        for n in t.notes:
            print("  note", n)
        for f in t.fails:
            print("  FAIL", f)
        return 1 if t.fails else 0
    finally:
        rig.stop()


# ====================================================================== desktop screenshots + pixel diff

DESKTOP_PAGES = ["home", "continue", "history", "stats", "watchlist", "local", "settings", "discover", "anime", "anime/9001",
                 "search-bar-open"]


def run_desktop(args):
    out = Path(args.desktop).resolve()
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(Path(args.dist).resolve(), fixed=True)
    try:
        rig.seed()
        rig.start_site()
        rig.start_browser(1366, 768, 1)
        rig.navigate(f"http://127.0.0.1:{rig.port}/#/home", wait=2.0)
        c = rig.cdp
        ids = c.ev("fetch('/api/v1/history?limit=50').then(r => r.json()).then(j => j.items.map(i => i.id))")
        pages = [p for p in DESKTOP_PAGES if p != "search-bar-open"] + [f"media/{ids[0]}"] + ["history?sessions"]
        for page in pages:
            if page == "history?sessions":
                c.ev("location.hash = '#/history'")
                time.sleep(1.5)
                c.ev("[...document.querySelectorAll('.segmented button')].find(b => b.textContent === 'Sessions').click()")
            else:
                c.ev(f"location.hash = '#/{page}'")
            time.sleep(2.5)
            c.ev("window.scrollTo(0, 0)")
            time.sleep(0.4)
            rig.shot(out / (page.replace("/", "-").replace("?", "-") + ".png"))
            print("shot", page)
        # the topbar search with results open (library search dropdown)
        c.ev("location.hash = '#/home'")
        time.sleep(1.5)
        c.ev("document.querySelector('.topbar input').focus()")
        c.call("Input.insertText", text="alpha")
        time.sleep(1.5)
        rig.shot(out / "search-dropdown.png")
        # a title page with a rail hover is not drivable here; Confirm dialog
        c.ev("location.hash = '#/history'")
        time.sleep(2)
        c.ev("[...document.querySelectorAll('.row-actions button')].find(b => /Remove/.test(b.getAttribute('aria-label') || '')).click()")
        time.sleep(0.8)
        rig.shot(out / "dialog.png")
        print("desktop shots in", out)
        return 0
    finally:
        rig.stop()


def run_compare(args):
    from PIL import Image, ImageChops
    a, b = Path(args.compare[0]), Path(args.compare[1])
    worst = 0
    names = sorted(p.name for p in a.glob("*.png"))
    for name in names:
        pa, pb = a / name, b / name
        if not pb.exists():
            print("MISSING", name)
            worst = 1
            continue
        ia, ib = Image.open(pa).convert("RGB"), Image.open(pb).convert("RGB")
        if ia.size != ib.size:
            print("SIZE", name, ia.size, ib.size)
            worst = 1
            continue
        diff = ImageChops.difference(ia, ib)
        box = diff.getbbox()
        n = sum(1 for px in diff.getdata() if px != (0, 0, 0)) if box else 0
        print(f"{'same     ' if not box else 'DIFFERENT'} {name}  differing pixels: {n} of {ia.size[0] * ia.size[1]}" + (f" bbox={box}" if box else ""))
        if box:
            worst = 1
            diff.point(lambda v: 255 if v else 0).save(b / f"diff-{name}")
    return worst


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="folder for the TV run's screenshots and report.json")
    ap.add_argument("--dist", default=str(ROOT / "web" / "dist"))
    ap.add_argument("--only", help="comma list of scenes: " + ",".join(SCENES))
    ap.add_argument("--ua", action="store_true", help="activate the TV layout through the WatchTrackerTV/ user agent instead of ?tv=1")
    ap.add_argument("--desktop", help="folder: 1366x768 desktop screenshots (no TV mode)")
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"), help="pixel-diff two --desktop folders")
    args = ap.parse_args()
    if args.compare:
        return run_compare(args)
    if args.desktop:
        return run_desktop(args)
    if not args.out:
        ap.error("--out, --desktop or --compare is required")
    return run_tv(args)


if __name__ == "__main__":
    sys.exit(main())
