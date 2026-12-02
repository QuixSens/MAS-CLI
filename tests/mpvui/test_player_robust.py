"""wt-player robustness in the real bundled mpv (windows open briefly; not in run_all).

  vendor\\python\\python.exe -s -m unittest tests.mpvui.test_player_robust        (PYTHONPATH=".;src")

Menus close when their control is used again and never overlap; volume is one indicator that follows mpv; a stalled open
has a window that can be closed and ends by itself; a stalled stream is reopened where it was; a fullscreen interface
does not pile up memory; quitting works while the interface script is busy.
"""

from __future__ import annotations

import ctypes
import json
import re
import shutil
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.helpers import make_media
from tests.mpvui.driver import Player
from tests.mpvui.test_player_ui import CLIP, DATA as _DATA, make_assets, wait
from watchtracker import player_ctl

DATA = _DATA.parent / "data-robust"


class Server(ThreadingHTTPServer):
    daemon_threads = True
    stall = False

    def __init__(self, path: Path):
        outer = self
        data = path.read_bytes()

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                if outer.stall == "always":
                    time.sleep(300)
                    return
                r = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
                a, b = (int(r[1]), int(r[2]) if r[2] else len(data) - 1) if r else (0, len(data) - 1)
                self.send_response(206 if r else 200)
                if r:
                    self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(b - a + 1))
                self.end_headers()
                try:
                    while a <= b:
                        if outer.stall:
                            time.sleep(300)
                            return
                        n = min(16384, b + 1 - a)
                        self.wfile.write(data[a:a + n])
                        a += n
                        time.sleep(0.02)
                except OSError:
                    pass
        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server_port}/{path.name}"


def private_mb(pid: int) -> float:
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("pf", ctypes.c_ulong)] + [(n, ctypes.c_size_t) for n in "abcdefghi"]
    k, ps = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
    k.OpenProcess.restype = ctypes.c_void_p
    h, m = ctypes.c_void_p(k.OpenProcess(0x1000, False, pid)), PMC()
    m.cb = ctypes.sizeof(m)
    ps.GetProcessMemoryInfo(h, ctypes.byref(m), m.cb)
    k.CloseHandle(h)
    return m.i / 2 ** 20


class Ui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_assets()
        shutil.rmtree(DATA, ignore_errors=True)
        cls.p = Player([CLIP, CLIP], extra=["--start=30", "--pause", "--autofit=1200x760", "--volume=50"], data_dir=DATA, log=True)
        time.sleep(1.5)

    @classmethod
    def tearDownClass(cls):
        errors = cls.p.lua_errors()
        cls.p.close()
        assert not errors, errors

    def hits(self):
        self.p.cmd("script-message-to", "wt_player", "wt-hits")
        time.sleep(0.25)
        line = [x for x in Path(self.p.logfile).read_text("utf-8", errors="replace").splitlines() if "HITS {" in x][-1]
        return {h["id"]: h for h in json.loads(line.split("HITS ", 1)[1])["hits"]}

    def click(self, hid):
        h = self.hits()[hid]
        self.p.click((h["x0"] + h["x1"]) // 2, (h["y0"] + h["y1"]) // 2)
        time.sleep(0.35)

    def menu(self):
        s = self.p.ui_state()
        return s["menu_id"] if s["menu"] == "true" else None

    def setUp(self):
        self.p.cmd("set", "pause", "yes")
        self.p.mouse(400, 300)
        self.p.key("F13")
        if self.menu():
            self.p.key("TAB")
        time.sleep(0.2)

    def test_every_menu_button_opens_and_closes_again(self):
        for _ in range(3):
            for b in ("settings", "sound", "subs", "audio", "speed", "episodes"):
                self.click(b)
                self.assertEqual(self.menu(), b)
                self.click(b)
                self.assertIsNone(self.menu(), b)

    def test_another_menu_replaces_and_a_page_closes_with_its_button(self):
        self.click("subs")
        self.click("sound")
        self.assertEqual((self.menu(), self.p.ui_state()["menu_depth"]), ("sound", "1"))
        self.click("settings")
        self.p.key("ENTER")                                   # into the first page
        self.assertEqual(self.p.ui_state()["menu_depth"], "2")
        self.click("settings")
        self.assertIsNone(self.menu())
        for k in ("TAB", "g"):
            self.p.key(k)
            self.assertIsNotNone(self.menu())
            self.p.key(k)
            self.assertIsNone(self.menu(), k)

    def test_outside_clicks_controls_and_files_close_it(self):
        self.click("settings")
        self.p.click(200, 200)
        time.sleep(0.3)
        self.assertIsNone(self.menu())
        self.assertIs(self.p.get("pause"), True)              # it closed the menu, it did not resume
        self.click("settings")
        self.click("play")
        self.assertIsNone(self.menu())
        self.assertIs(self.p.get("pause"), False)
        self.click("settings")
        self.p.key("?")
        s = self.p.ui_state()
        self.assertEqual((s["menu"], s["help"]), ("false", "true"))
        self.p.key("?")
        self.click("settings")
        self.p.cmd("playlist-next", "force")
        time.sleep(1)
        self.assertIsNone(self.menu())

    def test_the_panel_covers_what_lies_under_it(self):
        self.click("settings")
        h = self.hits()
        panel, close = h["menu-panel"], h["close"]
        # Wherever the panel overlaps another control, a click belongs to the panel: its title row is safe to click.
        self.p.click(panel["x0"] + 150, panel["y0"] + 20)
        self.assertEqual(self.menu(), "settings")
        self.assertIsNone(self.p.proc.poll())
        self.assertTrue(close)

    def test_volume_is_one_indicator_that_follows_mpv(self):
        p = self.p
        p.cmd("set", "volume", "50")
        time.sleep(2.2)                                       # the indicator has faded out
        before = int(p.ui_state()["vol_fades"])
        for _ in range(12):
            p.cmd("keypress", "UP")
            time.sleep(0.06)
        time.sleep(0.5)
        s = p.ui_state()
        self.assertEqual(p.get("volume"), 110)
        self.assertEqual(int(s["vol_fades"]) - before, 1)     # twelve steps: it appeared once, and stayed
        self.assertAlmostEqual(float(s["vol_v"]), 110, delta=0.6)
        for _ in range(40):
            p.cmd("keypress", "UP")
        p.cmd("keypress", "m")
        time.sleep(0.5)
        self.assertEqual((p.get("volume"), p.get("mute")), (130, True))
        p.cmd("keypress", "DOWN")
        time.sleep(0.4)
        self.assertEqual((p.get("volume"), p.get("mute")), (125, False))
        p.cmd("set", "volume", "33")                          # somebody else: shown too
        time.sleep(0.5)
        s = p.ui_state()
        self.assertGreater(float(s["vol_op"]), 0.5)
        time.sleep(2.4)
        s = p.ui_state()
        self.assertEqual((float(s["vol_op"]), p.get("volume")), (0.0, 33))

    def test_the_volume_slider_opens_only_at_the_volume_control(self):
        w, h = self.p.size()
        self.p.mouse(w // 4, h // 2 + 60)
        time.sleep(0.5)
        self.p.shot(DATA / "slider-closed.png", settle=0.1)
        m = self.hits()["mute"]
        updates = int(self.p.ui_state()["updates"])
        self.p.mouse((m["x0"] + m["x1"]) // 2, (m["y0"] + m["y1"]) // 2)
        time.sleep(0.5)
        self.assertGreater(int(self.p.ui_state()["updates"]), updates)

    def test_a_resting_menu_is_not_redrawn(self):
        self.click("settings")
        time.sleep(1.2)
        a = int(self.p.ui_state()["updates"])
        time.sleep(2)
        self.assertLessEqual(int(self.p.ui_state()["updates"]) - a, 3)


class Streams(unittest.TestCase):
    def setUp(self):
        self.d = DATA / self._testMethodName
        shutil.rmtree(self.d, ignore_errors=True)
        self.s = Server(make_media("perf-120s.mkv", 120))

    def tearDown(self):
        self.s.shutdown()

    def test_a_stalled_open_has_a_window_to_close(self):
        self.s.stall = "always"
        p = Player(self.s.url, data_dir=self.d, wait_playing=False)
        w = wait(lambda: player_ctl.windows_of(p.proc.pid), 8)
        self.assertTrue(w, "no window while opening")
        ctypes.windll.user32.PostMessageW(ctypes.c_void_p(w[0]), 0x10, 0, 0)
        self.assertEqual(p.proc.wait(5), 0)

    def test_an_open_that_never_finishes_ends_by_itself(self):
        self.s.stall = "always"
        p = Player(self.s.url, data_dir=self.d, wait_playing=False, opts={"wt_player-open_limit": "4"})
        self.assertEqual(p.proc.wait(10), 2)                  # "could not be opened": a launcher tries another source

    def test_a_stalled_stream_is_reopened_where_it_was(self):
        p = Player(self.s.url, data_dir=self.d, log=True, opts={"wt_player-stall_limit": "5"},
                   extra=["--cache=yes", "--demuxer-readahead-secs=2", "--demuxer-max-bytes=200KiB", "--cache-pause-wait=1", "--volume=0"])
        try:
            wait(lambda: (p.get("time-pos") or 0) > 2, 10)
            self.s.stall = True
            p.cmd("seek", "60", "absolute+exact")
            time.sleep(2)
            at = p.get("time-pos")
            self.s.stall = False                              # new connections work; the dead one stays dead
            self.assertTrue(wait(lambda: (p.get("time-pos") or 0) > 61 and not p.get("seeking"), 25), (at, p.get("time-pos")))
            self.assertEqual(p.lua_errors(), [])
        finally:
            p.close()

    def test_quit_works_while_the_script_is_busy(self):
        p = Player(CLIP, data_dir=self.d)
        p.cmd("keypress", "TAB")
        for _ in range(30):
            p.cmd("keypress", "UP")
        p.cmd("keypress", "q")
        self.assertEqual(p.proc.wait(4), 0)


class Memory(unittest.TestCase):
    def test_fullscreen_interface_does_not_pile_up_memory(self):
        make_assets()
        with Player(CLIP, data_dir=DATA / "mem", extra=["--fullscreen", "--loop=inf", "--volume=0"]) as p:
            time.sleep(2)
            base, peak, end = private_mb(p.proc.pid), 0.0, time.time() + 30
            n = 0
            while time.time() < end:
                p.cmd("keypress", "UP" if n % 40 < 20 else "DOWN")
                if n % 60 == 0:
                    p.cmd("keypress", "TAB")
                p.cmd("mouse", 300 + (n * 7) % 600, 400 + n % 50)
                n += 1
                peak = max(peak, private_mb(p.proc.pid))
                time.sleep(0.04)
            print(f"\nfullscreen {p.size()}: base {base:.0f} MB, peak {peak:.0f} MB")
            self.assertLess(peak - base, 900)                 # it was 3000-5000 at 3200x2000


if __name__ == "__main__":
    unittest.main()
