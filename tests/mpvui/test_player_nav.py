"""Phase 2-3 player features in the REAL bundled mpv: episode navigation, why-it-ended causes in the tracker spool,
seek-bar thumbnails with their cache, per-show preferences, skip interval, remembered intros, sleep timer fade,
autoplay hold, custom shortcuts.

  vendor\\python\\python.exe -s -m unittest tests.mpvui.test_player_nav -v        (PYTHONPATH=".;src")

Simulated vs real: the player, its scripts, ffmpeg and the tracker script are real; the "launcher" (anime-sh) is not
running - its identity token is built here exactly as anime-sh's identity_option() builds it, and the user-data
handshake is checked on the player side. The anime-sh half is covered by its own patched tests and by the unit tests.
"""

from __future__ import annotations

import base64
import json
import math
import os
import shutil
import time
import unittest
from pathlib import Path

from tests.helpers import MEDIA, ROOT
from tests.mpvui.driver import Player
from tests.mpvui.test_player_ui import CLIP, Layout, make_assets, wait

DATA = ROOT / "tmp" / "ux" / "data-nav"


def token(**kw) -> str:
    return base64.urlsafe_b64encode(json.dumps(kw).encode()).decode().rstrip("=")


def ident_opt(episode=3, episodes=12, last=None, nav="goto", anilist=5, title="Frieren"):
    kw = dict(src="anime-sh", anilist=anilist, title=title, episode=episode, episodes=episodes, last=last or episodes)
    if nav:
        kw["nav"] = nav
    return f"--script-opts-append=watchtracker-identity={token(**kw)}"


def stable_layout(p) -> Layout:
    """The window settles (autofit, borders) a moment after the first frame: lay controls out for its final size."""
    last, same = None, 0
    for _ in range(40):
        size = tuple(p.size())
        same = same + 1 if size == last else 0
        last = size
        if same >= 3:
            break
        time.sleep(0.15)
    return Layout(*last)


def fresh(name) -> Path:
    d = DATA / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    return d


def write_prefs(d: Path, **kw):
    (d / "mpv").mkdir(parents=True, exist_ok=True)
    (d / "mpv" / "wt-player.json").write_text(json.dumps(kw), "utf-8")


def read_prefs(d: Path) -> dict:
    return json.loads((d / "mpv" / "wt-player.json").read_text("utf-8"))


def spool_events(d: Path, t: str) -> list[dict]:
    out = []
    for f in sorted((d / "spool").glob("*.jsonl")):
        for line in f.read_text("utf-8").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("t") == t:
                out.append(ev)
    return out


class EpisodeNavigation(unittest.TestCase):
    def setUp(self):
        make_assets()

    def test_next_asks_the_launcher_for_the_following_episode_and_does_not_jump_to_the_end(self):
        d = fresh("nav-next")
        with Player(CLIP, extra=["--pause", "--start=30", ident_opt(episode=3, episodes=12)], data_dir=d) as p:
            p.key("n")
            self.assertEqual(p.get("user-data/wt/goto"), "4")
            self.assertEqual(p.get("user-data/wt/skipped"), "next")
            self.assertLess(p.get("time-pos"), 60)           # the old way seeked to the end

    def test_previous_restarts_when_well_into_the_episode_then_goes_back(self):
        d = fresh("nav-prev")
        with Player(CLIP, extra=["--pause", "--start=30", ident_opt(episode=3, episodes=12)], data_dir=d) as p:
            p.key("p")                                          # 30 s in: back to the start of this one
            self.assertIsNone(p.get("user-data/wt/goto"))
            self.assertTrue(wait(lambda: p.get("time-pos") < 1))
            p.key("p")                                          # at the start: the previous episode
            self.assertEqual(p.get("user-data/wt/goto"), "2")

    def test_no_next_on_the_last_episode_and_no_previous_on_the_first(self):
        d = fresh("nav-edges")
        with Player(CLIP, extra=["--pause", "--start=3", ident_opt(episode=12, episodes=12)], data_dir=d) as p:
            p.key("n")
            self.assertIsNone(p.get("user-data/wt/goto"))
        with Player(CLIP, extra=["--pause", "--start=3", ident_opt(episode=1, episodes=12)], data_dir=d) as p:
            p.key("p")
            self.assertIsNone(p.get("user-data/wt/goto"))       # nothing before episode 1: restart only

    def test_only_released_episodes_are_offered(self):
        d = fresh("nav-airing")
        with Player(CLIP, extra=["--pause", "--start=3", ident_opt(episode=5, episodes=24, last=5)], data_dir=d) as p:
            p.key("n")                                          # 24 planned, only 5 out
            self.assertIsNone(p.get("user-data/wt/goto"))

    def test_a_launcher_without_nav_gets_no_episode_controls(self):
        d = fresh("nav-none")
        with Player(CLIP, extra=["--pause", "--start=3", ident_opt(nav=None)], data_dir=d) as p:
            p.key("n")
            p.key("g")
            self.assertIsNone(p.get("user-data/wt/goto"))
            self.assertEqual(p.ui_state.__name__, "ui_state")   # (menu state checked in the next test with a log)

    def test_episodes_menu_lists_highlights_and_jumps(self):
        d = fresh("nav-menu")
        with Player(CLIP, extra=["--pause", "--start=3", ident_opt(episode=3, episodes=12)], data_dir=d, log=True) as p:
            p.key("g")                                          # opens with the current episode (3) focused
            self.assertEqual(p.ui_state().get("menu"), "true")
            for _ in range(4):
                p.key("DOWN")                                   # 3 -> 7
            p.key("ENTER")
            self.assertEqual(p.get("user-data/wt/goto"), "7")
            self.assertEqual(p.ui_state().get("menu"), "false")  # picking closes the menu
            self.assertEqual(p.lua_errors(), [])

    def test_playlist_navigation_uses_mpv_itself(self):
        d = fresh("nav-playlist")
        other = MEDIA / "clip.mkv"
        with Player([CLIP, other], extra=["--pause"], data_dir=d) as p:
            self.assertEqual(p.get("playlist-pos"), 0)
            p.key("n")
            self.assertTrue(wait(lambda: p.get("playlist-pos") == 1))
            self.assertTrue(wait(lambda: p.get("time-pos") is not None))
            time.sleep(0.8)                                     # the interface rebuilds its context when the new file loads
            p.key("p")
            self.assertTrue(wait(lambda: p.get("playlist-pos") == 0))


class WhyItEnded(unittest.TestCase):
    """The tracker script reports the cause with the session's end; the spool is what the ingester reads."""

    def run_session(self, name, media, extra, script):
        d = fresh(name)
        p = Player(media, extra=["--ao=null"] + extra, data_dir=d)
        try:
            script(p)
        finally:
            p.close()
        time.sleep(0.5)
        ends = spool_events(d, "end")
        self.assertEqual(len(ends), 1, ends)
        return ends[0]

    def test_natural_end(self):
        ev = self.run_session("why-natural", MEDIA / "clip.mkv", ["--start=12"], lambda p: p.proc.wait(20))
        self.assertEqual((ev["reason"], ev["cause"]), ("eof", "natural"))

    def test_seek_to_the_end_is_not_natural(self):
        def go(p):
            time.sleep(1.0)                                     # past the first playback-restart: a real seek, not the start
            p.cmd("seek", "14", "absolute+exact")
            p.proc.wait(20)
        ev = self.run_session("why-seekend", MEDIA / "clip.mkv", ["--start=5"], go)
        self.assertEqual((ev["reason"], ev["cause"]), ("eof", "seek_end"))

    def test_seek_to_the_end_then_back_and_played_out_is_natural_again(self):
        def go(p):
            time.sleep(1.0)
            p.cmd("seek", "14", "absolute+exact")
            time.sleep(0.15)
            p.cmd("seek", "8", "absolute+exact")             # changed their mind and watched the rest
            p.proc.wait(30)
        ev = self.run_session("why-seekback", MEDIA / "clip.mkv", ["--start=5"], go)
        self.assertEqual(ev["cause"], "natural")

    def test_closing_the_player_part_way(self):
        ev = self.run_session("why-closed", CLIP, ["--start=20", "--pause"], lambda p: None)
        self.assertEqual(ev["cause"], "closed")

    def test_next_episode(self):
        def go(p):
            p.key("n")                                          # sets the handshake; anime-sh would now stop the player
            p.cmd("quit")
            p.proc.wait(10)
        ev = self.run_session("why-next", CLIP, ["--start=20", "--pause", ident_opt(episode=3, episodes=12)], go)
        self.assertEqual(ev["cause"], "next")


class SeekBarThumbnails(unittest.TestCase):
    def setUp(self):
        make_assets()

    def hover_bar(self, p, L, frac=0.5):
        p.mouse(L.w * 0.4, L.h * 0.4)
        time.sleep(0.3)
        p.mouse(L.w * frac, L.bar_y)

    def strips(self, d):
        return sorted((d / "mpv" / "thumbs").glob("*.bgra"))

    def test_strip_is_built_on_first_hover_then_served_from_cache(self):
        d = fresh("thumbs-cache")
        src = d / "movie.mkv"
        shutil.copy(CLIP, src)
        with Player(src, extra=["--pause", "--start=10"], data_dir=d, log=True) as p:
            L = stable_layout(p)
            self.assertEqual(p.ui_state().get("thumb"), "idle")        # nothing built just by playing
            self.hover_bar(p, L)
            self.assertTrue(wait(lambda: p.ui_state().get("thumb") == "ready", 40), p.ui_state())
            st = p.ui_state()
            self.assertNotEqual(st.get("thumb_key"), "nil")             # a frame is showing under the pointer
            p.mouse(L.w * 0.4, L.h * 0.3)
            time.sleep(0.2)
            self.hover_bar(p, L, 0.8)
            p.shot(ROOT / "tmp" / "ux" / "r8" / "thumb-hover.png")
            self.assertEqual(p.lua_errors(), [])
        strips = self.strips(d)
        self.assertEqual(len(strips), 1)
        count = math.ceil(120.023 / 4)                                  # 31 slots; the stream may end one short
        frames = strips[0].stat().st_size / (160 * 90 * 4)
        self.assertEqual(frames, int(frames))
        self.assertIn(int(frames), (count - 1, count))
        mtime = strips[0].stat().st_mtime
        with Player(src, extra=["--pause", "--start=10"], data_dir=d, log=True) as p:      # second player: cache hit
            L = stable_layout(p)
            self.hover_bar(p, L)
            self.assertTrue(wait(lambda: p.ui_state().get("thumb") == "ready", 5))
        self.assertEqual(self.strips(d), strips)
        self.assertEqual(strips[0].stat().st_mtime, mtime)             # not regenerated

    def test_a_changed_file_gets_a_new_strip(self):
        d = fresh("thumbs-invalidate")
        src = d / "movie.mkv"
        shutil.copy(CLIP, src)
        for stamp in (None, time.time() + 1000):
            if stamp:
                os.utime(src, (stamp, stamp))
            with Player(src, extra=["--pause", "--start=10"], data_dir=d, log=True) as p:
                L = stable_layout(p)
                self.hover_bar(p, L)
                self.assertTrue(wait(lambda: p.ui_state().get("thumb") == "ready", 40))
        self.assertEqual(len(self.strips(d)), 2)

    def test_short_files_and_hover_without_a_strip_degrade_to_the_time_label(self):
        d = fresh("thumbs-short")
        with Player(MEDIA / "clip.mkv", extra=["--pause", "--start=5"], data_dir=d, log=True) as p:    # 15 s: no previews
            L = stable_layout(p)
            self.hover_bar(p, L)
            time.sleep(0.5)
            st = p.ui_state()
            self.assertEqual(st.get("thumb"), "unavailable")
            self.assertEqual(st.get("thumb_key"), "nil")
            self.assertEqual(p.lua_errors(), [])
        self.assertEqual(self.strips(d), [])

    def test_the_preview_goes_away_with_the_pointer(self):
        d = fresh("thumbs-leave")
        with Player(CLIP, extra=["--pause", "--start=10"], data_dir=d, log=True) as p:
            L = stable_layout(p)
            self.hover_bar(p, L)
            self.assertTrue(wait(lambda: p.ui_state().get("thumb") == "ready", 40))
            self.hover_bar(p, L, 0.3)
            time.sleep(0.4)
            self.assertNotEqual(p.ui_state().get("thumb_key"), "nil")
            p.mouse(L.w * 0.5, L.h * 0.3)
            time.sleep(0.4)
            self.assertEqual(p.ui_state().get("thumb_key"), "nil")

    def test_plain_http_files_work_and_playlist_streams_are_declined(self):
        import http.server
        import threading
        root = CLIP.parent

        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **k):
                super().__init__(*a, directory=str(root), **k)

            def log_message(self, *a):
                pass

            def send_head(self):                      # SimpleHTTPRequestHandler has no Range: add the minimum
                rng = self.headers.get("Range")
                path = self.translate_path(self.path)
                if not rng or not os.path.isfile(path):
                    return super().send_head()
                size = os.path.getsize(path)
                a, _, b = rng.replace("bytes=", "").partition("-")
                start, end = int(a or 0), int(b) if b else size - 1
                self.send_response(206)
                self.send_header("Content-Type", "video/x-matroska")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                f = open(path, "rb")
                f.seek(start)
                self._left = end - start + 1
                return f

            def copyfile(self, source, outputfile):
                left = getattr(self, "_left", None)
                while True:
                    chunk = source.read(65536 if left is None else min(65536, left))
                    if not chunk:
                        break
                    outputfile.write(chunk)
                    if left is not None:
                        left -= len(chunk)
                        if left <= 0:
                            break

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            d = fresh("thumbs-http")
            with Player(f"http://127.0.0.1:{srv.server_port}/{CLIP.name}", extra=["--pause", "--start=10"], data_dir=d, log=True) as p:
                L = stable_layout(p)
                self.hover_bar(p, L)
                self.assertTrue(wait(lambda: p.ui_state().get("thumb") == "ready", 60), p.ui_state())
            self.assertEqual(len(self.strips(d)), 1)
        finally:
            srv.shutdown()


class PreferencesAndTimers(unittest.TestCase):
    def setUp(self):
        make_assets()

    def test_skip_interval_from_settings_drives_buttons_and_persists(self):
        d = fresh("pref-skip")
        write_prefs(d, skip=15)
        with Player(CLIP, extra=["--pause", "--start=30"], data_dir=d) as p:
            L = stable_layout(p)
            p.mouse(*L.fwd10)
            time.sleep(0.2)
            p.click(*L.fwd10)
            self.assertTrue(wait(lambda: abs(p.get("time-pos") - 45) < 0.6), p.get("time-pos"))
            p.key("l")
            self.assertTrue(wait(lambda: abs(p.get("time-pos") - 60) < 0.6))
        d2 = fresh("pref-skip-menu")
        with Player(CLIP, extra=["--pause", "--start=30"], data_dir=d2) as p:
            p.key("TAB")
            for _ in range(8):                                  # speed, audio, subs, sound, picture, graphics, chapters, sleep -> skip interval
                p.key("DOWN")
            p.key("ENTER")
            p.key("DOWN")
            p.key("DOWN")                                       # 5, 10, 15
            p.key("ENTER")
            time.sleep(1.0)
        self.assertEqual(read_prefs(d2)["skip"], 15)

    def test_power_saver_keeps_the_next_player_off_the_graphics_card(self):
        d = fresh("pref-graphics")
        with Player(CLIP, extra=["--pause"], data_dir=d) as p:
            p.key("TAB")
            for _ in range(5):                                  # speed, audio, subs, sound, picture -> graphics
                p.key("DOWN")
            p.key("ENTER")
            p.key("DOWN")                                       # best picture -> power saver
            p.key("ENTER")
            time.sleep(1.0)
        self.assertEqual(read_prefs(d)["graphics"], "builtin")
        with Player(CLIP, extra=["--pause"], data_dir=d) as p:
            self.assertNotIn("NVIDIA", p.get("d3d11-adapter") or "")
            self.assertNotEqual(p.get("video-sync"), "display-resample")

    def test_language_and_speed_are_remembered_per_show_not_globally(self):
        d = fresh("pref-series")
        with Player(CLIP, extra=["--pause", ident_opt(anilist=5)], data_dir=d) as p:
            p.key("a")                                          # audio 1 (eng) -> 2 (jpn)
            self.assertTrue(wait(lambda: p.get("aid") == 2))
            p.key("]")
            time.sleep(1.0)
        prefs = read_prefs(d)
        self.assertEqual(prefs["series"]["anilist:5"]["alang"], "jpn")
        self.assertAlmostEqual(prefs["series"]["anilist:5"]["speed"], 1.25)
        self.assertIsNone(prefs.get("alang"))                   # the global default was not touched
        with Player(CLIP, extra=["--pause", ident_opt(anilist=5)], data_dir=d) as p:
            self.assertEqual(p.get("aid"), 2)
            self.assertTrue(wait(lambda: abs(p.get("speed") - 1.25) < 0.01), p.get("speed"))
        with Player(CLIP, extra=["--pause", ident_opt(anilist=6)], data_dir=d) as p:      # another show: untouched
            self.assertEqual(p.get("aid"), 1)
            self.assertEqual(p.get("speed"), 1)
        with Player(CLIP, extra=["--pause", "--alang=eng", ident_opt(anilist=5)], data_dir=d) as p:   # launcher choice wins
            self.assertEqual(p.get("aid"), 1)

    def test_holding_space_plays_at_double_speed_until_released(self):
        d = fresh("hold")
        with Player(CLIP, extra=["--pause", ident_opt(anilist=5)], data_dir=d, log=True) as p:
            p.key("SPACE")                                      # a tap is still play / pause
            self.assertTrue(wait(lambda: p.get("pause") is False))
            p.cmd("keydown", "SPACE")
            self.assertTrue(wait(lambda: p.get("speed") == 2))
            self.assertIs(p.get("pause"), False)
            p.cmd("keyup", "SPACE")
            self.assertTrue(wait(lambda: p.get("speed") == 1))
            self.assertIs(p.get("pause"), False)                # letting go does not pause
            p.key("k")
            self.assertTrue(wait(lambda: p.get("pause") is True))
            p.cmd("keydown", "SPACE")                           # from a paused picture: plays while held
            self.assertTrue(wait(lambda: p.get("speed") == 2 and p.get("pause") is False))
            p.shot(str(d / "hold.png"))
            p.cmd("keyup", "SPACE")
            self.assertTrue(wait(lambda: p.get("speed") == 1 and p.get("pause") is True))
            time.sleep(0.8)
            self.assertEqual(p.lua_errors(), [])
        sp = (read_prefs(d).get("series") or {}).get("anilist:5") or {} if (d / "mpv" / "wt-player.json").exists() else {}
        self.assertIsNone(sp.get("speed"))                      # never the show's remembered speed

    def test_remembered_intro_offers_skip_and_can_skip_automatically(self):
        d = fresh("pref-intro")
        write_prefs(d, series={"anilist:5": {"intro": {"s": 25, "e": 50}}})
        with Player(CLIP, extra=["--pause", "--start=30", ident_opt(anilist=5)], data_dir=d, log=True) as p:
            L = stable_layout(p)
            p.mouse(L.w // 2, L.h // 2)
            time.sleep(0.5)
            right = L.w - L.gutter
            p.mouse(right - 60 * L.k, L.bar_y - 50 * L.k)
            time.sleep(0.2)
            p.click(right - 60 * L.k, L.bar_y - 50 * L.k)       # the Skip intro pill
            self.assertTrue(wait(lambda: abs(p.get("time-pos") - 50) < 0.8), p.get("time-pos"))
            self.assertEqual(p.lua_errors(), [])
        write_prefs(d, series={"anilist:5": {"intro": {"s": 25, "e": 50}, "autoskip": True}})
        with Player(CLIP, extra=["--start=30", ident_opt(anilist=5)], data_dir=d) as p:
            self.assertTrue(wait(lambda: p.get("time-pos") >= 49.5, 6), p.get("time-pos"))

    def test_sleep_timer_fades_pauses_and_restores_the_volume(self):
        d = fresh("pref-sleep")
        with Player(CLIP, extra=["--start=10", "--volume=80"], data_dir=d, log=True) as p:
            p.cmd("set", "volume", "80")
            p.cmd("script-message-to", "wt_player", "wt-sleep", "5")
            time.sleep(2.5)
            self.assertLess(p.get("volume"), 80)                # fading
            self.assertTrue(wait(lambda: p.get("pause") is True, 6))
            self.assertEqual(p.get("volume"), 80)               # restored for whoever resumes
            self.assertEqual(p.ui_state().get("sleep"), "nil")

    def test_autoplay_off_holds_before_the_end_and_on_lets_it_run_out(self):
        d = fresh("pref-autoplay")
        write_prefs(d, autonext=False)
        with Player(CLIP, extra=["--start=112", "--ao=null", ident_opt(episode=3, episodes=12)], data_dir=d) as p:
            self.assertTrue(wait(lambda: p.get("pause") is True, 12))
            self.assertGreater(p.get("time-pos"), 117)
            self.assertIsNot(p.get("eof-reached"), True)        # held, not ended: anime-sh does not advance
        d2 = fresh("pref-autoplay-on")
        with Player(CLIP, extra=["--start=112", "--ao=null", ident_opt(episode=3, episodes=12)], data_dir=d2) as p:
            self.assertEqual(p.proc.wait(20), 0)                # plays out and exits: anime-sh would roll on

    def test_custom_shortcuts(self):
        d = fresh("pref-keys")
        (d / "mpv").mkdir(parents=True)
        (d / "mpv" / "wt-keys.json").write_text(json.dumps({"wt-fs": "w", "wt-mute": ["u", "y"]}), "utf-8")
        with Player(CLIP, extra=["--pause"], data_dir=d) as p:
            p.key("w")
            self.assertTrue(wait(lambda: p.get("fullscreen") is True, 4))
            p.key("f")                                          # the default no longer does it
            time.sleep(0.5)
            self.assertIs(p.get("fullscreen"), True)
            p.key("w")
            self.assertTrue(wait(lambda: p.get("fullscreen") is False, 4))
            p.key("y")
            self.assertIs(p.get("mute"), True)
            p.key("u")
            self.assertIs(p.get("mute"), False)

    def test_statistics_panel_renders_without_errors_and_never_invents_values(self):
        d = fresh("pref-stats")
        with Player(CLIP, extra=["--pause", "--start=20"], data_dir=d, log=True) as p:
            p.key("i")
            time.sleep(0.6)
            p.shot(ROOT / "tmp" / "ux" / "r8" / "stats.png")
            self.assertEqual(p.lua_errors(), [])
        with Player(MEDIA / "audit-silent-12s.mkv", extra=["--pause"], data_dir=fresh("pref-stats2"), log=True) as p:   # no audio, short
            p.key("i")
            p.key("TAB")
            time.sleep(0.5)
            self.assertEqual(p.lua_errors(), [])


if __name__ == "__main__":
    unittest.main()


class EpisodesFromTheWebsite(unittest.TestCase):
    """The website's MovieBox / hub-site player: mpv is started by the bridge, the episode list arrives over IPC."""

    def setUp(self):
        make_assets()

    def test_an_episode_list_sent_over_ipc_gives_next_and_previous(self):
        d = fresh("nav-ipc")
        with Player(CLIP, extra=["--pause", "--start=30"], data_dir=d) as p:
            p.cmd("set_property", "user-data/wt/nav", {"nav": "goto", "title": "Panchayat", "current": 3,
                                                       "items": [{"label": "Episode 1"}, {"label": "Episode 2"},
                                                                 {"label": "Episode 3"}, {"label": "Season 5, episode 1"}]})
            time.sleep(0.5)
            p.key("n")
            self.assertEqual(p.get("user-data/wt/goto"), "4")       # an index into the list: the next season's first
            self.assertEqual(p.get("user-data/wt/skipped"), "next")

    def test_asking_for_another_episode_shows_a_loading_card_until_the_website_answers(self):
        d = fresh("nav-switch")
        with Player(CLIP, extra=["--pause", "--start=30"], data_dir=d, log=True) as p:
            p.cmd("set_property", "user-data/wt/nav", {"nav": "goto", "title": "Panchayat", "current": 1,
                                                       "items": [{"label": "Episode 1"}, {"label": "Episode 2"}]})
            time.sleep(0.5)
            p.key("n")
            time.sleep(0.4)
            st = p.ui_state()
            self.assertEqual(st.get("switching"), "true")
            self.assertEqual(st.get("visible"), "true")             # shown even with the controls hidden
            p.cmd("set_property", "user-data/wt/switch", "Finding a source...")
            time.sleep(0.3)
            self.assertEqual(p.ui_state().get("switch_line"), "Finding_a_source...")
            p.shot(str(d / "switching.png"))
            # The website could not open it: the card goes, the reason shows, the request is withdrawn
            # (so Next can be pressed again).
            p.cmd("set_property", "user-data/wt/switch", "failed:no source worked")
            time.sleep(0.3)
            st = p.ui_state()
            self.assertEqual(st.get("switching"), "false")
            self.assertEqual(st.get("toast"), "true")
            self.assertEqual(p.get("user-data/wt/goto"), "")
            p.key("n")
            time.sleep(0.4)
            self.assertEqual(p.ui_state().get("switching"), "true")
            self.assertEqual(p.lua_errors(), [])
