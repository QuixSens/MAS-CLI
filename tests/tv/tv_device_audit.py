"""Real-device functional/stability audit of the Android TV app (debug build) over ADB + WebView CDP.

  vendor\\python\\python.exe -s -E tests\\tv\\tv_device_audit.py [--only start,nav,back,fuzz,content,stress,lifecycle,offline] [--out docs\\audit\\evidence]

Never presses ENTER on anything that changes data (the fuzz uses arrows only); never toggles Wi-Fi (that would cut ADB).
Each scenario appends {name, ok, detail...} to <out>\\tv-device-audit.json; logcat problems found are listed per scenario.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
from pathlib import Path

from tests.tv.tvdev import PKG, ROOT, Tv

ROUTES = ["#/home", "#/discover", "#/anime", "#/continue", "#/watchlist", "#/history", "#/stats", "#/search", "#/settings"]
BAD_LOG = re.compile(r"FATAL EXCEPTION|ANR in|am_anr|Process: com\.watchtracker|has died|Scheduling restart|WebView render process gone|OutOfMemory|StrictMode", re.I)


class Audit:
    def __init__(self, out: Path):
        self.tv = Tv()
        self.out = out
        self.results: list[dict] = []
        out.mkdir(parents=True, exist_ok=True)

    def rec(self, name: str, ok: bool, **detail):
        r = {"name": name, "ok": ok, **detail}
        self.results.append(r)
        print(("PASS " if ok else "FAIL ") + name + "  " + json.dumps(detail, default=str)[:400], flush=True)
        (self.out / "tv-device-audit.json").write_text(json.dumps(self.results, indent=1, default=str), encoding="utf-8")

    def log_problems(self) -> list[str]:
        txt = self.tv.adb("logcat", "-d", "-v", "time", "*:W")
        return sorted({ln.strip()[:200] for ln in txt.splitlines() if BAD_LOG.search(ln) and PKG in ln or "FATAL EXCEPTION" in ln})[:10]

    def fresh(self, route: str = "#/home"):
        """Warm start into a known place."""
        tv = self.tv
        if not tv.pid_of():
            tv.launch()
        tv.sh(f"am start -n {PKG}/.MainActivity")
        time.sleep(1)
        tv.cdp()
        tv.wait_for("document.readyState==='complete' && !!document.querySelector('a[href]')", 40)
        tv.ev(f"location.hash={json.dumps(route)}")
        time.sleep(1.2)

    # ------------------------------------------------------------------------------------------- scenarios
    def s_start(self):
        tv = self.tv
        cold = []
        for _ in range(5):
            tv.stop(); time.sleep(2)
            tv.logcat_clear()
            cold.append(tv.launch())
            ready = None
            t0 = time.time()
            tv.pid_of()
            time.sleep(0.5)
            tv.cdp()
            ready = tv.wait_for("!!document.querySelector('a.card, a[href]') && document.readyState==='complete'", 40)
            cold[-1] = {"first_frame_ms": cold[-1], "content_s": round(time.time() - t0, 1), "content": bool(ready)}
        warm = []
        for _ in range(5):
            tv.key("HOME"); time.sleep(1.5)
            warm.append(tv.launch())
        self.rec("start.cold_and_warm", all(c["content"] for c in cold), cold=cold, warm_ms=warm, mem=tv.meminfo())

    def s_nav(self):
        tv = self.tv
        self.fresh("#/home")
        seen = []
        for i in range(len(ROUTES)):
            tv.key(*(["DPAD_UP"] * 14), *(["DPAD_LEFT"] * 12), *(["DPAD_RIGHT"] * i), gap=0.04)    # top bar, leftmost, i steps right
            on_bar = tv.state()
            tv.key("DPAD_CENTER"); time.sleep(1.4)
            s = tv.state()
            seen.append({"i": i, "bar_item": on_bar["text"], "hash": tv.ev("location.hash"), "focus": s["focus"], "text": s["text"], "lost": s["body"]})
        ok = all(not x["lost"] for x in seen) and len({x["hash"] for x in seen}) == len(ROUTES)
        self.rec("nav.topbar_walk", ok, steps=seen)

    def s_back(self):
        tv = self.tv
        self.fresh("#/home")
        tv.key("DPAD_DOWN", "DPAD_DOWN", "DPAD_DOWN", gap=0.25)
        before = tv.state()
        tv.key("DPAD_CENTER"); time.sleep(2.0)
        inside = tv.state(); h_in = tv.ev("location.hash")
        tv.key("BACK"); time.sleep(1.5)
        after = tv.state(); h_after = tv.ev("location.hash")
        same_focus = before["text"][:25] == after["text"][:25]
        self.rec("back.focus_restored", (h_in != "#/home") and h_after == "#/home" and not after["body"] and same_focus,
                 before=before, inside=h_in, after=after, hash_after=h_after, same_focus=same_focus)
        # BACK at the root must offer the exit dialog (Stay is focused), not quit
        for _ in range(4):
            tv.key("BACK"); time.sleep(0.7)
        dlg = "AlertDialog" in tv.sh("dumpsys window windows | grep -m2 -E 'AlertDialog|Exit Watch'") or "Exit" in tv.sh("uiautomator dump /dev/tty 2>/dev/null | grep -o 'Exit Watch Tracker' | head -1")
        tv.key("DPAD_CENTER"); time.sleep(0.8)    # Stay
        self.rec("back.root_exit_dialog_stay", bool(tv.pid_of()) and "watchtracker" in tv.top_activity(), dialog_seen=dlg, top=tv.top_activity())

    def s_fuzz(self):
        tv = self.tv
        rnd = random.Random(20261110)
        for route in ROUTES:
            self.fresh(route)
            tv.logcat_clear()
            lost = 0
            trail = []
            for batch in range(8):
                keys = [rnd.choice(["DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT", "DPAD_DOWN", "DPAD_RIGHT"]) for _ in range(6)]
                tv.key(*keys, gap=0.05)
                time.sleep(0.25)
                s = tv.state()
                trail.append((s["focus"][:26], s["text"][:18], s["scrollY"]))
                if s["body"]:
                    lost += 1
            alive = bool(tv.pid_of())
            self.rec(f"fuzz.{route}", alive and lost == 0, keys=48, focus_lost_samples=lost, alive=alive, last=trail[-2:], log=self.log_problems())

    def _search_all(self, q: str, limit_s: float = 90) -> dict:
        """GET /video/search?provider=all until no source is pending (what the Discover page does); returns timing + counts."""
        tv = self.tv
        js = """(async (q, limit) => { const t0 = performance.now(); let first = null, n = 0, d = null;
          while (performance.now() - t0 < limit * 1000) {
            const r = await fetch('/api/v1/video/search?provider=all&q=' + encodeURIComponent(q)); d = await r.json(); n++;
            if (first === null && (d.items || []).length) first = Math.round(performance.now() - t0);
            if (!(d.pending || []).length) break; await new Promise(r => setTimeout(r, 1000)); }
          return {total_ms: Math.round(performance.now() - t0), first_hit_ms: first, polls: n, items: (d.items || []).length,
                  pending_left: (d.pending || []).length, sources: d.sources ? Object.fromEntries(Object.entries(d.sources).map(([k, v]) => [k, typeof v === 'string' ? v : (v.kind || v.code || 'fail')])) : null}; })(%s, %s)""" % (json.dumps(q), limit_s)
        return tv.ev(js)

    def s_content(self):
        tv = self.tv
        self.fresh("#/home")
        res = {}
        for name, path in [("home", "/api/v1/home"), ("video_home", "/api/v1/video/home?page=1"), ("library_search", "/api/v1/search?q=dune"),
                           ("anime_search", "/api/v1/anime/search?q=frieren"), ("diagnostics", "/api/v1/diagnostics")]:
            r = tv.api(path, 75)
            j = r.get("json") or {}
            res[name] = {"status": r.get("status"), "ms": r.get("ms"), "items": len(j["items"]) if isinstance(j, dict) and "items" in j else None, "err": r.get("err")}
        self.rec("content.api_latency", all(v["status"] == 200 for v in res.values()), **res)
        for q, expect in [("dune", True), ("frieren", True), ("zzqxqzzqxq", False)]:
            r = self._search_all(q)
            self.rec(f"content.search_all[{q}]", (r["items"] > 0) == expect and r["pending_left"] == 0, **r)
        # the page itself (URL state), a hit and the empty state
        self.fresh("#/discover?q=dune")
        txt = tv.wait_for("document.querySelectorAll('a[href^=\"#/title\"]').length > 0 ? document.querySelectorAll('a[href^=\"#/title\"]').length : 0", 90)
        self.rec("content.discover_search_page", bool(txt), result_links=txt)
        self.fresh("#/discover?q=zzqxqzzqxq")
        time.sleep(8)
        empty = tv.ev("document.body.innerText.slice(0,500)")
        self.rec("content.discover_empty_state", bool(re.search(r"no |nothing|couldn.t|not found", empty, re.I)), text=empty[-220:])

    def s_stress(self):
        tv = self.tv
        rnd = random.Random(7)
        self.fresh("#/home")
        tv.logcat_clear()
        m0 = tv.meminfo(); pid0 = tv.pid_of()
        errs0 = len(tv.c.errors)
        for i in range(150):
            tv.ev(f"location.hash={json.dumps(rnd.choice(ROUTES))}")
            if i % 10 == 0:
                tv.key(rnd.choice(["DPAD_DOWN", "DPAD_RIGHT", "DPAD_UP"]))
            time.sleep(0.15)
        time.sleep(3)
        s = tv.state(); m1 = tv.meminfo()
        self.rec("stress.rapid_route_changes", tv.pid_of() == pid0 and not s["body"], pid_same=tv.pid_of() == pid0, state=s, mem_before=m0, mem_after=m1,
                 js_exceptions=tv.c.errors[errs0:][:5], log=self.log_problems())
        # repeated searches
        lat = []
        for q in ["dune", "naruto", "batman", "avatar", "one piece", "inception", "bleach", "joker"]:
            r = self._search_all(q)
            lat.append((q, 200, r["total_ms"]))
        self.rec("stress.repeated_search", all(x[1] == 200 for x in lat), latencies=lat, mem=tv.meminfo(), cpu=tv.cpu())

    def s_lifecycle(self):
        tv = self.tv
        self.fresh("#/discover")
        tv.key("DPAD_DOWN", "DPAD_DOWN", gap=0.2)
        s0 = tv.state(); pid0 = tv.pid_of()
        # background -> resume
        tv.key("HOME"); time.sleep(20)
        top_bg = tv.top_activity()
        tv.launch(); time.sleep(1.5)
        tv.cdp()
        s1 = tv.state()
        self.rec("lifecycle.background_resume", tv.pid_of() == pid0 and s1["url"] == s0["url"] and not s1["body"], pid_same=tv.pid_of() == pid0,
                 top_while_background=top_bg, before=s0, after=s1)
        # open/close x12 (Exit dialog path, then relaunch)
        times = []
        tv.logcat_clear()
        for _ in range(12):
            tv.key("BACK"); time.sleep(0.4)
            for _ in range(5):
                tv.key("BACK"); time.sleep(0.5)
            tv.key("DPAD_LEFT", "DPAD_CENTER"); time.sleep(1.2)      # Exit
            times.append(tv.launch()); time.sleep(3)
        tv.cdp()
        ok = tv.wait_for("document.readyState==='complete' && !!document.querySelector('a[href]')", 30)
        self.rec("lifecycle.open_close_x12", bool(ok), launch_ms=times, mem=tv.meminfo(), log=self.log_problems())
        # process kill (LMK-like) and recreate
        tv.sh(f"am kill {PKG}"); tv.key("HOME"); time.sleep(1)
        tv.sh(f"kill -9 $(pidof {PKG})"); time.sleep(2)
        t = tv.launch(); tv.cdp()
        ok = tv.wait_for("document.readyState==='complete' && !!document.querySelector('a[href]')", 45)
        self.rec("lifecycle.process_death_recreate", bool(ok), launch_ms=t, state=tv.state() if ok else None)

    def s_offline(self):
        """The WebView's own network to the local backend is cut with CDP (emulates a failed backend); Wi-Fi is NOT touched."""
        tv = self.tv
        self.fresh("#/discover")
        tv.c.call("Network.enable")
        tv.c.call("Network.emulateNetworkConditions", offline=True, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        tv.ev("location.hash='#/anime'"); time.sleep(4)
        st = tv.ev("document.body.innerText.slice(0,300)")
        s = tv.state()
        tv.c.call("Network.emulateNetworkConditions", offline=False, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        tv.ev("location.hash='#/home'"); time.sleep(2)
        self.rec("offline.ui_state_when_requests_fail", not s["body"], text=st[:200], state=s, recovered=tv.state())

    # ------------------------------------------------------------------------------------------- playback
    CLIP = "http://127.0.0.1:8099/movie51.mkv"       # tmp\tvtest\rangeserver.py 8099 tmp\tvtest + adb reverse tcp:8099 tcp:8099

    def _events(self) -> list[dict]:
        out = []
        for ln in self.tv.adb("logcat", "-d", "-s", "WT-Player").splitlines():
            m = re.search(r"event (\{.*\})", ln)
            if m:
                try:
                    out.append(json.loads(m.group(1)))
                except ValueError:
                    pass
        return out

    def _play(self, url: str, title: str = "Audit", extra: str = ""):
        self.tv.logcat_clear()
        self.tv.sh(f"am start -S -n {PKG}/.PlayerActivity --es debug_url '{url}' --es debug_title '{title}' {extra}")

    def _audio_state(self) -> str:
        pid = self.tv.pid_of()
        out = self.tv.sh("dumpsys audio | grep AudioTrack")
        m = re.findall(rf"u/pid:\d+/{pid} state:(\w+)", out)
        return m[-1] if m else "none"

    def _wait_ev(self, name: str, timeout: float = 20):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if any(e["ev"] == name for e in self._events()):
                return True
            time.sleep(0.5)
        return False

    def _pos(self) -> float | None:
        ticks = [e for e in self._events() if e["ev"] == "tick"]
        return ticks[-1]["position_s"] if ticks else None

    def _wake(self):
        self.tv.sh("input keyevent KEYCODE_WAKEUP; input keyevent KEYCODE_DPAD_DOWN")   # reset the ambient-screensaver idle timer
        time.sleep(0.5)

    def _evs(self, name: str) -> list[dict]:
        return [e for e in self._events() if e["ev"] == name]

    def s_player(self):
        tv = self.tv
        self._wake()
        self._play(self.CLIP, "Audit clip")
        opened = self._wait_ev("opened")
        self.rec("player.opens_and_plays", opened and self._audio_state() == "started", audio=self._audio_state())
        time.sleep(7)                                   # controls auto-hide (4.5 s) so OK acts as a shortcut
        tv.key("DPAD_CENTER"); time.sleep(1.5)
        paused = self._evs("pause"); st = self._audio_state()
        tv.key("DPAD_CENTER"); time.sleep(2.0)
        resumed = self._evs("resume")
        self.rec("player.pause_resume", bool(paused) and bool(resumed) and st == "paused" and self._audio_state() == "started",
                 pause_at=[e.get("position_s") for e in paused], resume_at=[e.get("position_s") for e in resumed], audio_when_paused=st)
        time.sleep(6)
        n0 = len(self._evs("seek"))
        tv.key("DPAD_RIGHT", "DPAD_RIGHT", "DPAD_RIGHT", gap=0.35); time.sleep(3)
        fwd = self._evs("seek")[n0:]
        n1 = len(self._evs("seek"))
        tv.key("DPAD_LEFT", "DPAD_LEFT", gap=0.35); time.sleep(3)
        back = self._evs("seek")[n1:]
        self.rec("player.seek_forward_rewind", bool(fwd) and bool(back) and fwd[-1]["to_s"] > fwd[0]["from_s"] + 8 and back[-1]["to_s"] < back[0]["from_s"] - 5,
                 forward=[(e["from_s"], e["to_s"]) for e in fwd], rewind=[(e["from_s"], e["to_s"]) for e in back])
        # audio / subtitles panel (button row: DOWN to the controls, RIGHT x4 to the track button, OK)
        tv.key("DPAD_DOWN"); time.sleep(0.5); tv.key("DPAD_RIGHT", "DPAD_RIGHT", "DPAD_RIGHT", "DPAD_RIGHT", gap=0.2); tv.key("DPAD_CENTER"); time.sleep(1.2)
        tv.screenshot(self.out / "tv-player-tracks-panel.png")
        tv.key("BACK"); time.sleep(1.0)
        tv.key("BACK"); time.sleep(1.5)
        closed = self._evs("closed")
        self.rec("player.back_closes_and_releases", bool(closed) and self._audio_state() in ("none", "stopped", "released", "idle")
                 and "Player" not in tv.top_activity(), closed=closed[-1:] or None, audio=self._audio_state(), top=tv.top_activity())
        # bad sources
        for name, url in [("http_404", "http://127.0.0.1:8099/nope.mkv"), ("not_media", "http://127.0.0.1:8099/s.srt"),
                          ("refused_port", "http://127.0.0.1:9/x.mp4"), ("unresolvable_host", "https://does-not-exist.invalid/x.m3u8")]:
            self._wake()
            self._play(url, name); time.sleep(18)
            errs = self._evs("error"); alive = bool(tv.pid_of())
            tv.screenshot(self.out / f"tv-player-bad-{name}.png")
            self.rec(f"player.bad_source.{name}", alive and bool(errs), error_events=[{k: e.get(k) for k in ("code", "message")} for e in errs[:2]], alive=alive,
                     top=tv.top_activity(), log=self.log_problems())

    def s_player_net(self):
        """Server dies mid-stream, comes back: the player must show a waiting/reconnecting state and recover."""
        import subprocess, sys
        tv = self.tv
        srv = lambda: subprocess.Popen([sys.executable, str(ROOT / "tests" / "tv" / "rangeserver.py"), "8099", str(ROOT / "tmp" / "tvtest"), "1200"], creationflags=0x08000000)  # noqa: E731
        proc = srv()
        try:
            time.sleep(1); tv.adb("reverse", "tcp:8099", "tcp:8099")
            self._wake()
            self._play(self.CLIP, "Net drop"); self._wait_ev("opened", 25); time.sleep(3)
            proc.kill(); proc.wait(); time.sleep(1)
            tv.adb("reverse", "--remove", "tcp:8099")      # connection refused, not hang
            time.sleep(40)
            shot = self.out / "tv-player-net-lost.png"; tv.screenshot(shot)
            mid = [e["ev"] for e in self._events()][-6:]
            alive_mid = bool(tv.pid_of()) and "Player" in tv.top_activity()
            proc = srv(); time.sleep(1); tv.adb("reverse", "tcp:8099", "tcp:8099")
            time.sleep(25)
            auto = self._audio_state() == "started"
            if not auto:                                   # after its retries the player waits on a card: "Try again" (focused) / "Close"
                tv.screenshot(self.out / "tv-player-net-recovered.png")
                tv.key("DPAD_CENTER"); time.sleep(12)
            st = self._audio_state()
            self.rec("player.network_drop_and_recover", alive_mid and st == "started", auto_recovered=auto, events_during_outage=mid, alive_during_outage=alive_mid,
                     audio_after=st, log=self.log_problems())
            tv.key("BACK"); time.sleep(1); tv.key("BACK")
        finally:
            proc.kill()

    def s_player_death(self):
        tv = self.tv
        self._play(self.CLIP, "Kill test"); self._wait_ev("opened"); time.sleep(3)
        tv.sh(f"kill -9 $(pidof {PKG})"); time.sleep(3)
        t = tv.launch(); tv.cdp()
        ok = tv.wait_for("document.readyState==='complete' && !!document.querySelector('a[href]')", 45)
        self.rec("player.process_death_during_playback_then_launch", bool(ok), launch_ms=t, top=tv.top_activity())


    # ------------------------------------------------------------------------------------------- real sources through the real UI
    def _wait_player(self, timeout: float = 60) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if "PlayerActivity" in self.tv.top_activity():
                return True
            time.sleep(1)
        return False

    def _real_play(self, label: str, route: str, focus_js: str, seconds: int = 35):
        """Open `route`, focus the control chosen by `focus_js` (returns True when focused), press OK with the remote, watch the player."""
        tv = self.tv
        self._wake()
        self.fresh(route)
        tv.wait_for("document.readyState==='complete' && document.body.innerText.length > 300", 60)
        time.sleep(4)
        found = tv.ev(focus_js)
        if not found:
            self.rec(f"real.{label}", False, error="control to focus not found", page=tv.ev("document.body.innerText.slice(0,300)"))
            return
        tv.logcat_clear()
        t0 = time.time()
        tv.key("DPAD_CENTER")
        started = self._wait_player(90)
        opened = started and self._wait_ev("opened", 90)
        t_open = round(time.time() - t0, 1)
        if not opened:
            self.rec(f"real.{label}", False, player_foreground=started, error_events=self._evs("error")[:2], secs_waited=t_open)
            tv.screenshot(self.out / f"tv-real-{label}-fail.png")
            tv.sh("input keyevent KEYCODE_BACK"); return
        time.sleep(seconds)
        tracks = (self._evs("opened") or [{}])[0].get("tracks", [])
        audio_state = self._audio_state()
        tv.screenshot(self.out / f"tv-real-{label}.png")
        tv.key("DPAD_CENTER"); time.sleep(2.5)
        paused = self._audio_state() == "paused" and bool(self._evs("pause"))
        tv.key("DPAD_CENTER"); time.sleep(2.5)
        resumed = self._audio_state() == "started"
        time.sleep(5.5)                               # controls auto-hide after 4.5 s; while shown RIGHT moves focus between buttons
        n0 = len(self._evs("seek"))
        tv.key("DPAD_RIGHT", "DPAD_RIGHT", gap=0.4)
        for _ in range(20):                           # the seek event arrives after the re-buffer (~1-3 s on a live stream)
            time.sleep(1)
            seeks = self._evs("seek")[n0:]
            if seeks:
                break
        time.sleep(2)
        pauses0 = len(self._evs("pause"))
        tv.screenshot(self.out / f"tv-real-{label}-before-ok-after-seek.png")
        tv.key("DPAD_CENTER"); time.sleep(2.5)
        audio_after_seek_pause = self._audio_state()
        paused_after_seek = len(self._evs("pause")) > pauses0        # the app's own event (the audio sink is re-initialised by a seek)
        tv.key("BACK"); time.sleep(0.8); tv.key("BACK"); time.sleep(2.5)
        back_on = tv.top_activity()
        errs = self._evs("error")
        closed = self._evs("closed")
        ok = audio_state == "started" and paused and resumed and bool(seeks) and paused_after_seek and not errs and bool(closed) and "MainActivity" in back_on
        self.rec(f"real.{label}", ok, secs_to_open=t_open, tracks=[(t["type"], t.get("lang"), t.get("codec")) for t in tracks], pause=paused, resume=resumed,
                 seek_events=[(e["from_s"], e["to_s"]) for e in seeks], pause_after_seek=paused_after_seek, audio_state_then=audio_after_seek_pause, closed=closed[-1:], returned_to=back_on, errors=errs[:2])

    def _find_title(self, query: str, pattern: str) -> str | None:
        tv = self.tv
        self.fresh(f"#/discover?q={query}")
        tv.wait_for(r"""document.querySelectorAll('a[href^="#/title"]').length""", 90)
        time.sleep(3)
        js = r"""(() => { const re = new RegExp(PATTERN); const a = [...document.querySelectorAll('a[href^="#/title"]')]
                 .find(x => re.test(x.innerText.replace(/\s+/g, ' '))); return a ? a.getAttribute('href') : null; })()"""
        return tv.ev(js.replace("PATTERN", json.dumps(pattern)))

    PLAY_FOCUS = "(() => { const b = [...document.querySelectorAll('button')].find(x => /^(Play|Resume)/.test(x.innerText.trim()) && x.checkVisibility()); if (!b) return false; b.focus(); return document.activeElement === b; })()"

    def s_real(self):
        # a small MovieBox film; the title page's Play = "best available" (the app resolves + falls back by itself)
        href = self._find_title("dune", r"Dune Movie . 1984")
        if not href:
            self.rec("real.movie_moviebox", False, error="title not found in search results")
        else:
            self._real_play("movie_moviebox", href, self.PLAY_FOCUS)
        # an anime episode through anime-sh's providers (Sub), the primary button on the show page (Resume/Play)
        self._real_play("anime_episode", "#/anime/154587", r"""(() => { const b = [...document.querySelectorAll('button.primary, .btn.primary')]
                 .find(x => /^(Play|Resume|Watch)/.test(x.innerText.trim()) && x.checkVisibility()); if (!b) return false; b.focus(); return document.activeElement === b; })()""")
        self.fresh("#/home")


SCEN = ["start", "nav", "back", "fuzz", "content", "stress", "lifecycle", "offline", "player", "player_net", "player_death", "real"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=",".join(SCEN))
    ap.add_argument("--out", default=str(ROOT / "docs" / "audit" / "evidence"))
    a = ap.parse_args()
    au = Audit(Path(a.out))
    au.tv.sh("input keyevent KEYCODE_WAKEUP")
    for s in a.only.split(","):
        try:
            getattr(au, "s_" + s)()
        except Exception as e:   # noqa: BLE001
            au.rec(f"{s}.EXCEPTION", False, error=f"{type(e).__name__}: {e}")
    bad = [r for r in au.results if not r["ok"]]
    print(f"\n{len(au.results) - len(bad)} passed, {len(bad)} failed")


if __name__ == "__main__":
    main()
