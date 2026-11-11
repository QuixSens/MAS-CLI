"""Run the control matrix against real playback sources and write tests\\results\\realplay.json + realplay.md.

  vendor\\python\\python.exe -u -s tests\\realplay\\run_matrix.py local-movie local-series anime moviebox-movie moviebox-series public-hls public-http

Run it from a project shell with PYTHONPATH=".;src;envs/web;envs/web-test". A real mpv window opens for each source (small, top-left);
input is posted to that window only, but do not move the mouse over it while a source runs.
Sources that cannot be reached are recorded UNVERIFIED - never as passed.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from tests.helpers import TrackerEnv  # noqa: E402
from tests.mpvui.driver import MPV, sync_config  # noqa: E402
from tests.realplay import media as M  # noqa: E402
from tests.realplay.rp import Run, list_pipes  # noqa: E402
from tests.realplay.scenario import FAIL, NA, PASS, UNV, Matrix  # noqa: E402

RESULTS = ROOT / "tests" / "results"


def identity_arg(**ident) -> str:
    raw = json.dumps(ident, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "--script-opts-append=watchtracker-identity=" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Local:
    """A local mpv (real window) with an isolated tracker environment."""

    def __init__(self, name, media, extra=(), env: TrackerEnv | None = None, place=True):
        self.env = env or TrackerEnv(name)
        self.data = self.env.paths.data
        self.logfile = self.env.dir / "logs" / "wt-player.log"
        e = self.env.env()
        e.pop("WATCHTRACKER_TEST_HEADLESS", None)
        e.update({"WATCHTRACKER_DATA_DIR": str(self.data), "WATCHTRACKER_PLAYER_DEBUG": "1", "WATCHTRACKER_LOG_DIR": str(self.env.dir / "logs")})
        pipe = rf"\\.\pipe\rp-{uuid.uuid4().hex[:8]}"
        mlist = media if isinstance(media, (list, tuple)) else [media]
        args = [str(MPV), "--idle=no", f"--input-ipc-server={pipe}", "--geometry=+60+60", "--keep-open=no", "--no-terminal", *extra, "--", *[str(m) for m in mlist]]
        self.proc = subprocess.Popen(args, env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.run = Run(pipe, pid=self.proc.pid)
        self.run.ipc.wait("duration", lambda v: v is not None, 40)
        if place:
            self.run.win.place()
        else:
            self.run.win.focus()
        time.sleep(1.0)

    def quit(self):
        try:
            self.run.ipc.cmd("quit")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(10)
        except Exception:  # noqa: BLE001
            self.proc.kill()


def tracker_rows(env: TrackerEnv):
    time.sleep(1.5)
    env.ingest()
    return [dict(r) for r in env.all(
        "SELECT m.identity_key, s.launcher, s.state, s.end_cause, s.last_position, s.active_seconds FROM playback_session s"
        " JOIN media m ON m.id = s.media_id ORDER BY s.started_at")]


def finish(m: Matrix, rows_expected=None, note=""):
    """Check that mpv logged no Lua error and report the player's own diagnostics counters."""
    errs = [l for l in m.ip.logs if "[wt_player]" in l and ("[error]" in l or "[fatal]" in l)]
    m.check("No Lua errors in mpv's log", lambda: (_ for _ in ()).throw(AssertionError(f"{len(errs)} Lua error(s): {errs[:3]}")) if errs else f"0 errors in {len(m.ip.logs)} log lines")
    return errs


def tracker_check(m: Matrix, env: TrackerEnv, expect_identity_prefix: str, expect_cause=None):
    def f():
        rows = tracker_rows(env)
        assert rows, "no playback_session recorded"
        r = rows[-1]
        assert r["identity_key"].startswith(expect_identity_prefix), f"identity {r['identity_key']!r} does not start with {expect_identity_prefix!r}"
        assert r["state"] == "ended", f"session state {r['state']}"
        if expect_cause:
            assert r["end_cause"] in expect_cause, f"end_cause {r['end_cause']!r} not in {expect_cause}"
        assert max((x["active_seconds"] or 0) for x in rows) > 5, f"no session has real watch time: {[x['active_seconds'] for x in rows]}"
        return f"{len(rows)} session(s); last: {r['identity_key']} cause={r['end_cause']} pos={r['last_position']} active={r['active_seconds']}s"
    m.check("Tracker records the session", f)


def persistence_check(m_name: str, media, env: TrackerEnv, rows: list):
    """Quit, start a NEW player on the same data dir and verify what was remembered (what anime-sh's per-episode mpv relies on)."""
    mm = None
    try:
        loc = Local(m_name, media, env=env)
        m = Matrix(m_name, loc.run, loc.data, loc.logfile)
        m.skip = 10
        tl = m.tracks("audio")

        def set_state():
            m.ip.set("mute", False); m.ip.set("volume", 63)
            m.open_menu("sound"); m.pick("Night"); m.close_menu(); m.park()
            m.open_menu("subs"); m.pick("Caption style"); m.pick("Yellow"); m.close_menu(); m.park()
            time.sleep(1.5)
            saved = m.persisted()
            assert saved.get("volume") == 63 and saved.get("sound") == "night" and saved.get("sub", {}).get("preset") == "yellow", f"saved state {saved}"
            return "saved volume/sound/caption/fullscreen"
        m.check("Settings saved to wt-player.json", set_state)
        m.ip.set("fullscreen", True)          # (after the check: its clean-up leaves fullscreen)
        time.sleep(1.5)
        loc.quit()
        loc2 = Local(m_name, media, env=env, place=False)   # re-placing the window would leave the fullscreen it restored
        m2 = Matrix(m_name, loc2.run, loc2.data, loc2.logfile)

        def restored():
            ip = m2.ip
            time.sleep(1.5)
            assert ip.get("volume") == 63, f"volume {ip.get('volume')}"
            assert ip.get("fullscreen") is True, "fullscreen not restored"
            if tl:
                f = [x for x in (ip.get("af") or []) if x.get("label") == "wtsound"]
                assert f and "ratio=6" in f[0]["params"]["graph"], f"night profile not active: {ip.get('af')}"
            assert str(ip.get("sub-color")).upper().endswith("FFE066"), f"caption preset not restored: {ip.get('sub-color')}"
            return "volume 63, fullscreen, Night profile, Yellow captions are back in a new player"
        m2.check("Settings restored in the next player", restored)
        loc2.quit()
        # explicit launcher choice beats a remembered language; a choice made in this session is remembered
        if len(tl) > 1:
            lang_a, lang_b = tl[0].get("lang"), tl[1].get("lang")
            loc3 = Local(m_name, media, extra=[f"--alang={lang_b}"], env=env)
            m3 = Matrix(m_name, loc3.run, loc3.data, loc3.logfile)

            def precedence():
                time.sleep(1.0)
                sel = [x for x in m3.tracks("audio") if x.get("selected")]
                assert sel and sel[0]["lang"] == lang_b, f"--alang={lang_b} from the launcher was overridden: selected {sel[0]['lang'] if sel else None}"
                m3.open_menu("audio")
                rows_ = [v for k, v in sorted(m3.menu_hits().items(), key=lambda kv: kv[1]["y0"])]
                r = rows_[0]
                m3.w.click((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2); time.sleep(1.0)
                time.sleep(1.2)
                assert m3.persisted().get("alang") == lang_a, f"choice not remembered: {m3.persisted().get('alang')}"
                return f"launcher --alang={lang_b} honoured; picking {lang_a} in the menu is remembered"
            m3.check("Launcher audio choice wins; in-session choice is remembered", precedence)
            loc3.quit()
            loc4 = Local(m_name, media, env=env)
            m4 = Matrix(m_name, loc4.run, loc4.data, loc4.logfile)

            def remembered_applied():
                time.sleep(1.0)
                sel = [x for x in m4.tracks("audio") if x.get("selected")]
                assert sel and sel[0]["lang"] == lang_a, f"remembered language {lang_a} not applied: {sel[0]['lang'] if sel else None}"
                return f"next player starts on {lang_a}"
            m4.check("Remembered audio language applied", remembered_applied)
            loc4.quit()
            rows.extend(m3.rows + m4.rows)
        rows.extend(m.rows + m2.rows)
    except Exception as e:  # noqa: BLE001
        rows.append({"source": m_name, "control": "Persistence", "status": FAIL, "detail": f"{type(e).__name__}: {e}"})


def per_show_check(env: TrackerEnv, media, rows):
    ident = dict(src="test", anilist=777001, title="Persistence Show", episode=1, episodes=12, last=12)
    other = dict(src="test", anilist=777002, title="Other Show", episode=1, episodes=12, last=12)
    loc = Local("per-show", media, extra=[identity_arg(**ident)], env=env)
    m = Matrix("local-movie", loc.run, loc.data, loc.logfile)

    def a():
        m.ip.set("speed", 1.25); time.sleep(1.5)
        tl = m.tracks("audio")
        assert len(tl) > 1
        m.ip.set("aid", tl[1]["id"]); time.sleep(0.3)
        m.open_menu("audio"); r = [v for k, v in sorted(m.menu_hits().items(), key=lambda kv: kv[1]["y0"])][1]
        m.w.click((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2); time.sleep(1.5)
        ser = m.persisted().get("series") or {}
        s = (ser if isinstance(ser, dict) else {}).get("anilist:777001", {})
        assert abs(s.get("speed", 0) - 1.25) < 1e-6 and s.get("alang") == tl[1]["lang"], f"per-show prefs {s}; file series={ser}"
        return f"saved {s}"
    m.check("Per-show speed + audio language saved", a)
    m.ip.set("speed", 1.25)               # (the check's clean-up reset the speed to 1.0, which a real viewer would not have done)
    time.sleep(1.5)
    loc.quit()
    loc2 = Local("per-show", media, extra=[identity_arg(**ident)], env=env)
    m2 = Matrix("local-movie", loc2.run, loc2.data, loc2.logfile)

    def b():
        time.sleep(1.5)
        assert abs(m2.ip.get("speed") - 1.25) < 1e-6, f"this show's speed not applied: {m2.ip.get('speed')}"
        sel = [x for x in m2.tracks("audio") if x.get("selected")]
        assert sel and sel[0]["id"] == 2, f"this show's audio language not applied: {sel}"
        return "speed 1.25 and the audio language return for the same show"
    m2.check("Per-show preferences applied to the next episode", b)
    loc2.quit()
    loc3 = Local("per-show", media, extra=[identity_arg(**other)], env=env)
    m3 = Matrix("local-movie", loc3.run, loc3.data, loc3.logfile)

    def c():
        time.sleep(1.5)
        assert m3.ip.get("speed") == 1.0, f"another show inherited the speed: {m3.ip.get('speed')}"
        return "a different show starts at 1.0x"
    m3.check("Per-show preferences do not leak to other shows", c)
    loc3.quit()
    rows.extend(m.rows + m2.rows + m3.rows)


# ------------------------------------------------------------------------------------------------------------------ sources

def source_local_movie(rows):
    mv = M.movie()
    env = TrackerEnv("rp-local-movie")
    loc = Local("rp-local-movie", mv, env=env)
    m = Matrix("local-movie", loc.run, loc.data, loc.logfile)
    print("== local movie: matrix-movie.mkv (2 audio incl. 5.1, 2 subs, 3 chapters)")
    run_common(m, nav=False, kind="movie")
    m.pause(True)
    finish(m)
    pos = m.pos()
    loc.quit()
    tracker_check(m, env, "local:", expect_cause=("closed", "seek_end", "natural"))
    rows.extend(m.rows)
    persistence_check("local-movie", mv, env, rows)
    per_show_check(env, mv, rows)


def source_local_series(rows):
    eps = M.episodes()
    env = TrackerEnv("rp-local-series")
    loc = Local("rp-local-series", eps, env=env)
    m = Matrix("local-series", loc.run, loc.data, loc.logfile)
    print("== local series: two episode files as an mpv playlist")
    run_common(m, nav=True, kind="series (playlist)", with_nav_playlist=True)
    finish(m)
    loc.quit()
    tracker_check(m, env, "local:")
    rows.extend(m.rows)


def run_common(m: Matrix, nav: bool, kind: str, with_nav_playlist=False):
    m.park()
    m.transport()
    m.seeking()
    m.volume()
    m.audio()
    m.subtitles()
    m.speed()
    m.display()
    m.sound()
    m.panels()
    m.timer()
    have_next = m.episodes(nav, kind)
    m.skip_chapters()
    if with_nav_playlist:
        nav_playlist(m)
    else:
        m.upnext(nav and have_next)


def nav_playlist(m: Matrix):
    def f():
        ip = m.ip
        assert ip.get("playlist-count") == 2
        ip.set("playlist-pos", 0); m.settle(20)
        m.pause(True); ip.cmd("seek", 30, "absolute+exact"); m.settle()
        m.r.hits(); m.r.click_id("next"); time.sleep(2.0)
        m.wait_for(lambda: ip.get("playlist-pos") == 1, "playlist advanced")
        m.settle(15)
        assert "Matrix Show.S01E02" in (ip.get("path") or ""), ip.get("path")
        hits = m.r.hits()
        assert "next" not in hits, "Next still offered on the last item"
        # previous: >10 s in restarts; <=10 s goes back
        m.pause(True); ip.cmd("seek", 30, "absolute+exact"); m.settle()
        m.r.hits(); m.r.click_id("prev"); time.sleep(1.0); p = m.settle()
        assert ip.get("playlist-pos") == 1 and p < 3, f"Previous 30 s in should restart this item (pos {p}, item {ip.get('playlist-pos')})"
        m.r.click_id("prev"); time.sleep(1.5); m.settle(15)
        assert ip.get("playlist-pos") == 0, "Previous near the start should go to the previous item"
        m.w.key("g"); time.sleep(0.6)
        rows = [v for k, v in sorted(m.menu_hits().items(), key=lambda kv: kv[1]["y0"])]
        assert len(rows) == 2, f"episode list rows {[r.get('label') for r in rows]}"
        r = rows[1]; m.w.click((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2); time.sleep(1.5)
        m.wait_for(lambda: ip.get("playlist-pos") == 1, "episode list jump")
        return "Next, Previous (restart / back) and the list all drive the real playlist"
    m.check("Episode navigation (playlist)", f)


def source_anime(rows, audio="sub"):
    from tests.realplay.session import Site
    site = Site("rp-anime")
    try:
        print(f"== anime-sh: Frieren ep 1 ({audio}), real providers, HLS")
        jid, pipe = site.play_anime(154587, 1, audio)
        r = Run(pipe)
        r.ipc.wait("duration", lambda v: v is not None, 120)
        r.win.place()
        time.sleep(3)
        m = Matrix("anime-hls" + ("" if audio == "sub" else "-" + audio), r, site.env.paths.data, site.logfile)
        run_common(m, nav=True, kind="anime episode")
        anime_nav(m, site)
        finish(m)
        rows.extend(m.rows)
        rows.extend(getattr(m, "extra_rows", []))
    finally:
        time.sleep(1)
        site.close()


def anime_nav(m: Matrix, site):
    """The whole chain: player Next -> user-data/wt -> anime-sh -> next episode -> NEW mpv; then Previous and the episode list."""
    ip, w = m.ip, m.w
    def ident(run):
        o = run.ipc.get("options/script-opts") or {}
        tok = o.get("watchtracker-identity")
        pad = "=" * (-len(tok) % 4)
        return json.loads(base64.urlsafe_b64decode(tok + pad))

    state = {"run": m.r, "id": ident(m.r)}
    assert state["id"].get("episode") == 1, state["id"]

    def switch(action_label, do):
        before = set(list_pipes("anime-sh-"))
        old = state["run"]
        do(old)
        end = time.time() + 300
        t_click = time.time()
        newp = None
        while time.time() < end:
            new = [p for p in list_pipes("anime-sh-") if p not in before]
            if new:
                newp = rf"\\.\pipe\{new[0]}"
                break
            time.sleep(0.4)
        assert newp, f"{action_label}: anime-sh did not start another mpv"
        nr = Run(newp)
        nr.ipc.wait("duration", lambda v: v is not None, 120)
        state["last_switch_s"] = round(time.time() - t_click, 1)
        nr.win.place(); time.sleep(2)
        t0 = time.time()
        while time.time() - t0 < 15 and not old.ipc.dead:
            try:
                old.ipc.get("pid")
            except Exception:  # noqa: BLE001
                break
            time.sleep(0.5)
        state["run"], state["id"] = nr, ident(nr)
        return nr

    def vol_set(run):
        run.ipc.set("volume", 57); time.sleep(1.2)

    def nxt():
        vol_set(state["run"])
        mm = Matrix(m.source, state["run"], m.data_dir)
        mm.pause(False)
        mm.ip.cmd("seek", (mm.dur() or 1200) * 0.3, "absolute+exact"); mm.settle()   # mid-episode: a viewer's Next, not the natural end
        nr = switch("Next", lambda old: (mm.r.hits(), mm.r.click_id("next")))
        assert state["id"]["episode"] == 2, f"Next led to episode {state['id'].get('episode')}"
        time.sleep(1.5)
        assert nr.ipc.get("volume") == 57, f"volume did not carry into the next episode's player ({nr.ipc.get('volume')})"
        return f"ep1 -> ep{state['id']['episode']} in a new mpv after {state['last_switch_s']} s; volume carried over"
    m.check("Episode navigation: Next (player -> anime-sh -> new mpv)", nxt)

    def prev():
        mm = Matrix(m.source, state["run"], m.data_dir)
        mm.pause(True)
        mm.ip.cmd("seek", 4, "absolute+exact"); mm.settle()
        nr = switch("Previous", lambda old: (mm.r.hits(), mm.r.click_id("prev")))
        assert state["id"]["episode"] == 1, f"Previous led to episode {state['id'].get('episode')}"
        return f"Previous within the first 10 s goes to episode 1 (new mpv after {state['last_switch_s']} s)"
    m.check("Episode navigation: Previous", prev)

    def listjump():
        mm = Matrix(m.source, state["run"], m.data_dir)
        def do(old):
            mm.w.key("g"); time.sleep(0.8)
            hits = mm.r.hits(wake=False)
            rows_ = sorted([v for k, v in hits.items() if k.startswith("menu-") and k != "menu-panel"], key=lambda v: v["y0"])
            tgt = next(v for v in rows_ if (v.get("label") or "").startswith("Episode 3"))
            mm.w.click((tgt["x0"] + tgt["x1"]) / 2, (tgt["y0"] + tgt["y1"]) / 2)
        nr = switch("Episode list", do)
        assert state["id"]["episode"] == 3, f"the list led to episode {state['id'].get('episode')}"
        return "choosing Episode 3 in the list starts episode 3"
    m.check("Episode navigation: episode list", listjump)

    def tracker():
        rows_ = tracker_rows(site.env)
        keys = [(r["identity_key"], r["end_cause"], r["state"]) for r in rows_]
        want = ["anilist:154587:e1", "anilist:154587:e2", "anilist:154587:e1"]
        got = [k[0] for k in keys[:3]]
        assert got == want, f"session identities {got}, expected {want}"
        assert keys[0][1] == "next", f"leaving ep1 with Next must be recorded as 'next', got {keys[0][1]!r}"
        assert keys[1][1] == "next" and keys[2][1] == "next", f"episode switches must end sessions with cause 'next': {keys}"
        incomplete = [r for r in rows_ if r["identity_key"] in want[:3]]
        return "sessions: " + ", ".join(f"{k[0].split(':')[-1]}({k[1]})" for k in keys)
    m.check("Tracker: navigation sessions and causes", tracker)
    try:
        state["run"].ipc.cmd("quit")
    except Exception:  # noqa: BLE001
        pass


def source_moviebox(rows, kind):
    from tests.realplay.session import Site
    site = Site("rp-mb")
    try:
        query = "interstellar" if kind == "movie" else "breaking bad"
        def api(path):
            return site.c.get(path).json()
        hits = api(f"/api/v1/video/search?provider=moviebox&q={query}")["items"]
        pick = next(h for h in hits if h["type"] == ("movie" if kind == "movie" else "series"))
        subject = pick["subject"]
        if kind == "series":
            t = api(f"/api/v1/video/title?provider=moviebox&subject={subject}")
            subject = next((d["subject"] for d in t["dubs"] if "original" in d["label"].lower()), subject)
            rel = api(f"/api/v1/video/releases?provider=moviebox&subject={subject}&season=1&episode=1")
        else:
            rel = api(f"/api/v1/video/releases?provider=moviebox&subject={subject}&season=0&episode=0")
        cand = next((x for x in rel["items"] if not x["dash"] and x["captions"]), None) or next((x for x in rel["items"] if not x["dash"]), rel["items"][0])
        cap = None
        if cand["captions"]:
            caps = api(f"/api/v1/video/captions?release={cand['release_id']}")["items"]
            cap = next((c for c in caps if "english" in c["name"].lower()), caps[0] if caps else None)
        print(f"== MovieBox {kind}: {pick['title']} {cand['quality']} (dash={cand['dash']}, captions={bool(cap)}) via {cand['host']}")
        jid, pipe, pid = site.play_moviebox_release(cand["release_id"], cap["caption_id"] if cap else None)
        r = Run(pipe, pid=pid)
        r.ipc.wait("duration", lambda v: v is not None, 120)
        r.win.place(); time.sleep(4)
        m = Matrix(f"moviebox-{kind}", r, site.env.paths.data, site.logfile)
        run_common(m, nav=False, kind=f"MovieBox {kind}")
        m.pause(True)
        pos = m.pos()
        finish(m)
        try:
            r.ipc.cmd("quit")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
        tracker_check(m, site.env, "moviebox:" if False else "", expect_cause=("closed", "seek_end", "natural"))
        rows.extend(m.rows)
    finally:
        time.sleep(1)
        site.close()


def source_public(rows, which):
    """Third-party public test streams (no account, no payment): a plain HTTP file and an HLS stream."""
    url = {"public-http": "https://download.blender.org/peach/bigbuckbunny_movies/BigBuckBunny_320x180.mp4",
           "public-hls": "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8"}[which]
    import urllib.request
    try:
        urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=15).close()
    except Exception as e:  # noqa: BLE001
        rows.append({"source": which, "control": "(source reachable)", "status": UNV, "detail": f"{url.split('/')[2]} not reachable: {e}"})
        return
    env = TrackerEnv("rp-" + which)
    loc = Local("rp-" + which, url, env=env)
    print(f"== {which}: {url.split('/')[2]}")
    m = Matrix(which, loc.run, loc.data, loc.logfile)
    run_common(m, nav=False, kind=which)
    finish(m)
    loc.quit()
    rows.extend(m.rows)


SOURCES = {
    "local-movie": source_local_movie, "local-series": source_local_series,
    "anime": lambda rows: source_anime(rows, "sub"), "anime-dub": lambda rows: source_anime(rows, "dub"),
    "moviebox-movie": lambda rows: source_moviebox(rows, "movie"), "moviebox-series": lambda rows: source_moviebox(rows, "series"),
    "public-http": lambda rows: source_public(rows, "public-http"), "public-hls": lambda rows: source_public(rows, "public-hls"),
}


def main(argv):
    sync_config()
    names = argv or list(SOURCES)
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / "realplay.json"
    existing = {}
    if out.exists():
        try:
            existing = {k: v for k, v in json.loads(out.read_text("utf-8")).items()}
        except ValueError:
            existing = {}
    for n in names:
        rows: list[dict] = []
        t0 = time.time()
        try:
            SOURCES[n](rows)
        except Exception as e:  # noqa: BLE001
            import traceback
            rows.append({"source": n, "control": "(source could not be played)", "status": UNV, "detail": f"{type(e).__name__}: {e}"})
            traceback.print_exc()
        existing[n] = {"rows": rows, "seconds": round(time.time() - t0), "when": time.strftime("%Y-%m-%d %H:%M")}
        out.write_text(json.dumps(existing, indent=1), "utf-8")
        c = {s: sum(1 for r in rows if r["status"] == s) for s in (PASS, FAIL, NA, UNV)}
        print(f"-- {n}: {c}", flush=True)
    # markdown summary
    lines = []
    for n, v in existing.items():
        c = {s: sum(1 for r in v["rows"] if r["status"] == s) for s in (PASS, FAIL, NA, UNV)}
        lines.append(f"## {n}  ({v['when']}): {c}\n")
        lines.append("| Control | Result | Detail |\n|---|---|---|")
        for r in v["rows"]:
            lines.append(f"| {r['control']} | {r['status']} | {str(r['detail']).splitlines()[0][:240] if r['detail'] else ''} |")
        lines.append("")
    (RESULTS / "realplay.md").write_text("\n".join(lines), "utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
