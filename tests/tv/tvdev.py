"""Real-device helpers for the Android TV app: ADB + the WebView's DevTools protocol (debug builds only).

  from tests.tv.tvdev import Tv
  tv = Tv()                       # serial from $WT_TV_SERIAL, default 192.168.1.8:5555
  tv.launch(); tv.cdp()           # starts MainActivity, attaches to the WebView
  tv.key("DPAD_DOWN"); tv.state() # page URL + focused element

Run with the project's Python:  vendor\\python\\python.exe -s -E tests\\tv\\<script>.py
Needs a *debug* build installed on the TV (the release build has no WebView debugging) and ADB authorised.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "envs" / "web-test"))
from tests.web.tv_nav_check import CDP   # noqa: E402  (stdlib websocket CDP client)

ADB = str(ROOT / "tools" / "android" / "sdk" / "platform-tools" / "adb.exe")
PKG = "com.watchtracker.tv"
STATE_JS = r"""(() => { const a = document.activeElement || {};
  return {url: location.pathname + location.search, title: document.title, focus: (a.tagName || '') + '#' + (a.id || '') + '.' + String(a.className || '').slice(0, 30),
    text: String(a.innerText || a.value || a.getAttribute && a.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 60),
    body: a === document.body || a === document.documentElement || a.id === 'root', ready: document.readyState, scrollY: Math.round(scrollY),
    h1: (document.querySelector('h1') || {}).innerText || ''}; })()"""


class Tv:
    def __init__(self, serial: str | None = None):
        self.serial = serial or os.environ.get("WT_TV_SERIAL", "192.168.1.8:5555")
        self.c: CDP | None = None
        self.pid: str = ""

    # ---------------------------------------------------------------- adb
    def adb(self, *args: str, timeout: int = 60, check: bool = False) -> str:
        env = dict(os.environ, MSYS_NO_PATHCONV="1", MSYS2_ARG_CONV_EXCL="*")
        p = subprocess.run([ADB, "-s", self.serial, *args], capture_output=True, timeout=timeout, env=env)
        out = p.stdout.decode("utf-8", "replace").replace("\r", "")
        if check and p.returncode:
            raise RuntimeError(f"adb {args}: {p.stderr.decode('utf-8', 'replace')}")
        return out

    def sh(self, cmd: str, timeout: int = 60) -> str:
        return self.adb("shell", cmd, timeout=timeout)

    def key(self, *names: str, gap: float = 0.0):
        """Several key events in ONE adb call (controls auto-hide, adb start-up costs ~0.3 s)."""
        parts = [f"input keyevent KEYCODE_{n}" + (f"; sleep {gap}" if gap else "") for n in names]
        self.sh("; ".join(parts))

    def text(self, s: str):
        self.sh("input text '" + s.replace(" ", "%s") + "'")

    def pid_of(self) -> str:
        return self.sh(f"pidof {PKG}").strip().split(" ")[0]

    def launch(self, activity: str = ".MainActivity", wait: bool = True) -> int | None:
        out = self.sh(f"am start {'-W ' if wait else ''}-n {PKG}/{activity}")
        m = re.search(r"TotalTime: (\d+)", out)
        return int(m.group(1)) if m else None

    def stop(self):
        self.sh(f"am force-stop {PKG}")

    def top_activity(self) -> str:
        out = self.sh("dumpsys activity activities | grep -E 'topResumedActivity|ResumedActivity' | head -2")
        m = re.search(r"(com\.watchtracker\.tv/[\w.]+|com\.[\w.]+/[\w.$]+)", out)
        return m.group(1) if m else out.strip()

    def logcat_clear(self):
        self.adb("logcat", "-c")

    def logcat(self, *tags: str, extra: str = "") -> str:
        spec = [f"{t}:V" for t in tags] + ["*:S"] if tags else ["*:W"]
        return self.adb("logcat", "-d", "-v", "time", *spec, *(extra.split() if extra else []))

    def screenshot(self, path: Path):
        p = subprocess.run([ADB, "-s", self.serial, "exec-out", "screencap", "-p"], capture_output=True, timeout=60,
                           env=dict(os.environ, MSYS_NO_PATHCONV="1"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(p.stdout)

    def meminfo(self) -> dict:
        out = self.sh(f"dumpsys meminfo {PKG}")
        g = lambda pat: (int(m.group(1)) if (m := re.search(pat, out)) else None)   # noqa: E731
        return {"pss_kb": g(r"TOTAL PSS:\s+(\d+)"), "rss_kb": g(r"TOTAL RSS:\s+(\d+)"), "java_kb": g(r"Java Heap:\s+(\d+)"),
                "native_kb": g(r"Native Heap:\s+(\d+)"), "views": g(r"Views:\s+(\d+)"), "activities": g(r"Activities:\s+(\d+)"),
                "webviews": g(r"WebViews:\s+(\d+)")}

    def cpu(self) -> str:
        return self.sh(f"top -b -n 1 -m 40 | grep -E 'PID|{PKG}' | head -4")

    # ---------------------------------------------------------------- CDP
    def cdp(self, port: int = 9333, tries: int = 40) -> CDP:
        self.pid = self.pid_of()
        if not self.pid:
            raise RuntimeError("app not running")
        last = None
        for _ in range(tries):
            self.adb("forward", f"tcp:{port}", f"localabstract:webview_devtools_remote_{self.pid}")
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5))
                page = next(t for t in tabs if t.get("type") == "page")
                self.c = CDP(page["webSocketDebuggerUrl"])
                self.c.call("Runtime.enable")
                return self.c
            except Exception as e:   # noqa: BLE001 - page not up yet
                last = e
                time.sleep(0.5)
        raise RuntimeError(f"no WebView page: {last}")

    def ev(self, expr: str):
        assert self.c
        return self.c.ev(expr)

    def state(self) -> dict:
        return self.ev(STATE_JS)

    def wait_for(self, expr: str, timeout: float = 20, every: float = 0.3):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                v = self.ev(expr)
                if v:
                    return v
            except Exception:   # noqa: BLE001
                pass
            time.sleep(every)
        return None

    def api(self, path: str, timeout_s: float = 60) -> dict:
        """GET a backend endpoint from inside the page (cookie session); returns status, ms, body length, parsed json."""
        js = f"""(async () => {{ const t0 = performance.now(); const ctl = new AbortController(); setTimeout(() => ctl.abort(), {int(timeout_s * 1000)});
          try {{ const r = await fetch({json.dumps(path)}, {{signal: ctl.signal}}); const tx = await r.text();
            let j = null; try {{ j = JSON.parse(tx); }} catch (e) {{}}
            return {{status: r.status, ms: Math.round(performance.now() - t0), len: tx.length, json: j}}; }}
          catch (e) {{ return {{status: 0, ms: Math.round(performance.now() - t0), err: String(e)}}; }} }})()"""
        return self.ev(js)
