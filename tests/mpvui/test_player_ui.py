"""End-to-end tests of the wt-player interface in the REAL bundled mpv (a window opens briefly per test class).

  vendor\\python\\python.exe -s -m unittest tests.mpvui.test_player_ui -v

What is checked is behaviour, not pixels: every control is exercised through mpv's own input layer (clicks at the
button's position, key presses) and the effect is read back from mpv's properties. Screenshots of the same states are
taken by tmp\\ux scripts during design work; they are not asserted on.
Scratch state only: the player's settings file goes to tmp\\ux\\data-test, never to data\\.
"""

from __future__ import annotations

import json
import shutil
import time
import unittest
from pathlib import Path

from tests.helpers import MEDIA, ROOT, make_media
from tests.mpvui.driver import Player, sync_config

CLIP = ROOT / "tmp" / "ux" / "media" / "ui-test.mkv"       # 720p, 2 audio + 2 subtitle tracks, 3 chapters
SURROUND = ROOT / "tmp" / "ux" / "media" / "ui-surround.m4a"
DATA = ROOT / "tmp" / "ux" / "data-test"


def ffmpeg(*args):
    import subprocess
    from tests.helpers import FFMPEG, NO_WINDOW
    subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", *args], check=True, creationflags=NO_WINDOW)


def make_assets():
    CLIP.parent.mkdir(parents=True, exist_ok=True)
    if not CLIP.exists():
        (CLIP.parent / "en.srt").write_text("1\n00:00:02,000 --> 00:01:50,000\nEnglish line\n", encoding="utf-8")
        (CLIP.parent / "es.srt").write_text("1\n00:00:02,000 --> 00:01:50,000\nLinea espanola\n", encoding="utf-8")
        (CLIP.parent / "chapters.txt").write_text(
            ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=20000\ntitle=Opening\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=20000\nEND=100000\ntitle=Part A\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=100000\nEND=120000\ntitle=Ending\n", encoding="utf-8")
        d = CLIP.parent
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=120", "-f", "lavfi", "-i", "sine=frequency=440:duration=120",
               "-f", "lavfi", "-i", "sine=frequency=660:duration=120", "-i", str(d / "en.srt"), "-i", str(d / "es.srt"),
               "-i", str(d / "chapters.txt"), "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3", "-map", "4", "-map_metadata", "5",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35", "-g", "24", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", "-c:s", "srt",
               "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn", "-metadata:s:s:0", "language=eng",
               "-metadata:s:s:1", "language=spa", str(CLIP))
    if not SURROUND.exists():
        ins = []
        for f in (440, 880, 220, 110, 1000, 2000):
            ins += ["-f", "lavfi", "-i", f"sine=frequency={f}:duration=20"]
        ffmpeg(*ins, "-filter_complex", "[0][1][2][3][4][5]join=inputs=6:channel_layout=5.1(side)[a]", "-map", "[a]",
               "-c:a", "aac", "-b:a", "192k", str(SURROUND))


def wait(pred, timeout=8.0, every=0.1):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(every)
    return pred()


class Layout:
    """Where the controls are for a window of w x h (mirrors main.lua: k = h/760 clamped 0.9..2.8)."""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.k = max(0.9, min(2.8, h / 760))
        k = self.k
        self.gutter = max(16 * k, min(36 * k, w * 0.03))
        self.ctrl_y = h - 42 * k
        self.bar_y = h - 82 * k
        self.box = 44 * k
        g, b = self.gutter, self.box
        self.play = (g + b / 2 - 6 * k, self.ctrl_y)
        self.back10 = (self.play[0] + b, self.ctrl_y)
        self.fwd10 = (self.play[0] + 2 * b, self.ctrl_y)
        self.mute = (self.play[0] + 3 * b, self.ctrl_y)
        rx = w - g + 2 * k
        self.fs = (rx - b / 2, self.ctrl_y)
        self.settings = (rx - 1.5 * b, self.ctrl_y)
        self.sound = (rx - 2.5 * b, self.ctrl_y)
        self.subs = (rx - 3.5 * b, self.ctrl_y)
        self.audio = (rx - 4.5 * b, self.ctrl_y)


class PlayerUiTest(unittest.TestCase):
    p: Player

    @classmethod
    def setUpClass(cls):
        make_assets()
        shutil.rmtree(DATA, ignore_errors=True)
        cls.p = Player(CLIP, extra=["--start=30", "--pause", "--autofit-larger=100%x100%"], data_dir=DATA)
        last, same = None, 0
        for _ in range(40):                       # wait for the window to settle at its final size
            size = tuple(cls.p.size())
            same = same + 1 if size == last else 0
            last = size
            if same >= 3:
                break
            time.sleep(0.15)
        cls.L = Layout(*last)

    @classmethod
    def tearDownClass(cls):
        cls.p.close()

    def setUp(self):
        p = self.p
        p.cmd("set", "pause", "yes")
        p.cmd("seek", "30", "absolute+exact")
        wait(lambda: abs(p.get("time-pos") - 30) < 0.5)
        p.mouse(self.L.w // 2, self.L.h // 2)
        time.sleep(0.25)

    def click(self, xy):
        self.p.mouse(*xy)
        time.sleep(0.2)
        self.p.click(*xy)

    # ------------------------------------------------------------------ transport
    def test_play_pause_button(self):
        self.click(self.L.play)
        self.assertIs(self.p.get("pause"), False)
        self.click(self.L.play)
        self.assertIs(self.p.get("pause"), True)

    def test_skip_buttons_seek_ten_seconds(self):
        self.click(self.L.fwd10)
        self.assertTrue(wait(lambda: abs(self.p.get("time-pos") - 40) < 0.6), self.p.get("time-pos"))
        self.click(self.L.back10)
        self.assertTrue(wait(lambda: abs(self.p.get("time-pos") - 30) < 0.6), self.p.get("time-pos"))

    def test_rapid_clicks_are_not_swallowed_as_double_clicks(self):
        for _ in range(3):
            self.p.mouse(*self.L.fwd10)
            self.p.cmd("mouse", int(self.L.fwd10[0]), int(self.L.fwd10[1]), 0, "single")
        self.assertTrue(wait(lambda: abs(self.p.get("time-pos") - 60) < 1.0), self.p.get("time-pos"))

    def test_seek_bar_click_and_keys(self):
        p, L = self.p, self.L
        bx0 = L.gutter + 14 * L.k + 58 * L.k      # bar starts after the time label; wide tolerance below
        bx1 = L.w - bx0 + 2 * L.gutter - 2 * L.gutter
        self.click((L.w * 0.5, L.bar_y))
        self.assertTrue(wait(lambda: 45 < p.get("time-pos") < 75), p.get("time-pos"))
        p.cmd("seek", "30", "absolute+exact")
        wait(lambda: abs(p.get("time-pos") - 30) < 0.6)
        p.key("RIGHT")
        self.assertTrue(wait(lambda: abs(p.get("time-pos") - 35) < 0.6))
        p.key("l")
        self.assertTrue(wait(lambda: abs(p.get("time-pos") - 45) < 0.6))
        p.key("Shift+LEFT")
        self.assertTrue(wait(lambda: abs(p.get("time-pos") - 15) < 0.6))

    def test_click_on_picture_toggles_pause(self):
        self.p.mouse(self.L.w // 2, self.L.h // 3)
        time.sleep(0.2)
        self.p.click(self.L.w // 2, self.L.h // 3)
        self.assertIs(self.p.get("pause"), False)

    # ------------------------------------------------------------------ volume, speed, fullscreen
    def test_volume_mute_and_speed_keys(self):
        p = self.p
        p.cmd("set", "volume", "50")
        p.key("UP")
        self.assertEqual(p.get("volume"), 55)
        p.key("DOWN")
        p.key("DOWN")
        self.assertEqual(p.get("volume"), 45)
        p.key("m")
        self.assertIs(p.get("mute"), True)
        p.key("m")
        self.assertIs(p.get("mute"), False)
        p.key("]")
        self.assertAlmostEqual(p.get("speed"), 1.25)
        p.key("[")
        p.key("[")
        self.assertAlmostEqual(p.get("speed"), 0.75)
        p.key("BS")
        self.assertEqual(p.get("speed"), 1)

    def test_fullscreen_button_and_key(self):
        p = self.p
        self.click(self.L.fs)
        self.assertTrue(wait(lambda: p.get("fullscreen") is True, 4))
        p.key("ESC")
        self.assertTrue(wait(lambda: p.get("fullscreen") is False, 4))
        p.key("f")
        self.assertTrue(wait(lambda: p.get("fullscreen") is True, 4))
        p.key("f")
        self.assertTrue(wait(lambda: p.get("fullscreen") is False, 4))
        time.sleep(0.6)
        w, h = p.size()
        self.assertEqual((w, h), (self.L.w, self.L.h))     # back to the windowed size

    # ------------------------------------------------------------------ tracks and menus
    def test_audio_and_subtitle_menus_select_tracks(self):
        p = self.p
        p.cmd("set", "sid", "no")
        self.click(self.L.subs)                       # opens the subtitle menu
        time.sleep(0.3)
        p.key("DOWN")                                 # Off -> English
        p.key("ENTER")
        self.assertTrue(wait(lambda: p.get("sid") == 1), p.get("sid"))
        p.key("DOWN")
        p.key("ENTER")                                # -> Spanish
        self.assertTrue(wait(lambda: p.get("sid") == 2), p.get("sid"))
        p.key("ESC")
        p.key("a")                                    # cycles audio 1 -> 2
        self.assertTrue(wait(lambda: p.get("aid") == 2), p.get("aid"))
        p.key("c")                                    # subs: 2 -> off
        self.assertTrue(wait(lambda: p.get("sid") in (False, "no", None)))

    def test_subtitle_sync_keys(self):
        p = self.p
        p.cmd("set", "sub-delay", "0")
        p.key("x")
        p.key("x")
        self.assertAlmostEqual(p.get("sub-delay"), 0.2, places=2)
        p.key("z")
        self.assertAlmostEqual(p.get("sub-delay"), 0.1, places=2)
        p.cmd("set", "sub-delay", "0")

    def test_menu_blocks_picture_clicks_and_escape_closes(self):
        p = self.p
        self.click(self.L.settings)
        time.sleep(0.3)
        self.p.click(self.L.w // 4, self.L.h // 3)    # outside the panel: closes it, must NOT toggle pause
        self.assertIs(p.get("pause"), True)
        self.click(self.L.settings)
        time.sleep(0.3)
        p.key("ESC")
        time.sleep(0.2)
        self.p.click(self.L.w // 4, self.L.h // 3)    # menu closed: now it is a click on the picture
        self.assertIs(p.get("pause"), False)

    def test_chapter_skip_button_jumps_past_the_intro(self):
        p, L = self.p, self.L
        p.cmd("seek", "5", "absolute+exact")
        wait(lambda: abs(p.get("time-pos") - 5) < 0.5)
        p.mouse(L.w // 2, L.h // 2)
        time.sleep(0.4)
        right = L.w - L.gutter
        self.click((right - 60 * L.k, L.bar_y - 30 * L.k - 20 * L.k))   # the "Skip intro" pill above the seek bar
        self.assertTrue(wait(lambda: abs(p.get("time-pos") - 20) < 0.8), p.get("time-pos"))


class SoundProfileTest(unittest.TestCase):
    """Every sound profile builds a filter graph mpv accepts, for stereo and for 5.1 sources."""

    def run_profiles(self, media):
        make_assets()
        shutil.rmtree(DATA / "sound", ignore_errors=True)
        with Player(media, extra=["--ao=null", "--pause"], data_dir=DATA / "sound") as p:
            seen = {}
            for _ in range(7):
                af = p.get("af")
                # mpv rebuilds the audio chain after a filter change; give it a moment (no output at all fails)
                self.assertTrue(wait(lambda: p.get("audio-out-params"), 3), f"no audio output after {af}")
                seen[json.dumps(af, sort_keys=True)] = af
                p.key("e")
                time.sleep(0.4)
            return list(seen.values())

    def test_stereo_source(self):
        chains = self.run_profiles(CLIP)
        self.assertGreaterEqual(len(chains), 6)       # original, balanced, dialogue, night, cinema, music, custom (+ wrap)

    def test_surround_source_uses_centre_lifting_downmix(self):
        chains = self.run_profiles(SURROUND)
        graphs = [c[0]["params"]["graph"] for c in chains if c]
        self.assertTrue(any(g.startswith("pan=stereo|FL=") and "FC" in g for g in graphs), graphs)
        self.assertTrue(any(g.startswith("alimiter") for g in graphs), "Cinema keeps the layout, limiter only")


class PersistenceAndIdentityTest(unittest.TestCase):
    def test_volume_and_sound_profile_survive_the_next_player(self):
        make_assets()
        d = DATA / "persist"
        shutil.rmtree(d, ignore_errors=True)
        with Player(CLIP, extra=["--pause"], data_dir=d) as p:
            p.cmd("set", "volume", "63")
            p.key("e")                                 # balanced -> dialogue boost
            time.sleep(1.0)
        saved = json.loads((d / "mpv" / "wt-player.json").read_text("utf-8"))
        self.assertEqual(saved["volume"], 63)
        self.assertEqual(saved["sound"], "dialogue")
        with Player(CLIP, extra=["--pause"], data_dir=d) as p:
            self.assertEqual(p.get("volume"), 63)
            self.assertIn("highpass", p.get("af")[0]["params"]["graph"])

    def test_launcher_choices_win_over_remembered_languages(self):
        make_assets()
        d = DATA / "lang"
        shutil.rmtree(d, ignore_errors=True)
        (d / "mpv").mkdir(parents=True)
        (d / "mpv" / "wt-player.json").write_text(json.dumps({"alang": "jpn", "slang": "spa"}), "utf-8")
        with Player(CLIP, extra=["--pause", "--alang=eng"], data_dir=d) as p:       # anime-sh passes --alang for the chosen dub
            self.assertEqual(p.get("aid"), 1)
        with Player(CLIP, extra=["--pause"], data_dir=d) as p:                      # nothing chosen: the remembered one applies
            self.assertEqual(p.get("aid"), 2)
            self.assertEqual(p.get("sid"), 2)


if __name__ == "__main__":
    unittest.main()
