"""Does mpv take mouse-pos from posted messages or from the real cursor? Local file, real window."""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time, uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.realplay.rp import Run, user32, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP
from tests.mpvui.driver import sync_config, MPV, ROOT

sync_config()
pipe = rf"\\.\pipe\rp-{uuid.uuid4().hex[:8]}"
data = ROOT / "tmp" / "rp-data"
env = {**os.environ, "WATCHTRACKER_DATA_DIR": str(data), "WATCHTRACKER_AUTOSTART": "0", "WATCHTRACKER_SPOOL_DIR": str(data / "spool"),
       "WATCHTRACKER_PLAYER_DEBUG": "1", "WATCHTRACKER_LOG_DIR": str(data / "logs")}
p = subprocess.Popen([str(MPV), "--idle=no", f"--input-ipc-server={pipe}", "--geometry=+60+60", "--autofit=1280x720", "--keep-open=no",
                      "--no-terminal", "--", str(ROOT / "tests/media/Hundred Seconds (2022).mkv")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
r = Run(pipe, pid=p.pid)
ip, w = r.ipc, r.win
ip.wait("duration", lambda v: v is not None, 30); time.sleep(1.5)
pt = wt.POINT(); user32.GetCursorPos(ctypes.byref(pt)); print("real cursor", pt.x, pt.y)
rc = wt.RECT(); user32.GetWindowRect(w.hwnd, ctypes.byref(rc)); print("window rect", rc.left, rc.top, rc.right, rc.bottom)
def mp_(): return ip.get("mouse-pos")
w.move(300, 400); time.sleep(0.4); print("after move 300,400 ->", mp_())
w.move(900, 500); time.sleep(0.4); print("after move 900,500 ->", mp_())
user32.PostMessageW(w.hwnd, WM_LBUTTONDOWN, 1, w._lp(100, 100)); time.sleep(0.2); print("after DOWN(100,100) ->", mp_())
user32.PostMessageW(w.hwnd, WM_LBUTTONUP, 0, w._lp(100, 100)); time.sleep(0.2); print("after UP ->", mp_())
w.move(500, 300); time.sleep(0.4); print("after move 500,300 ->", mp_())
hits = r.hits()
sk = hits["seek"]; y = (sk["y0"] + sk["y1"]) / 2
print("seek bar", sk)
w.drag(sk["x0"] + 100, y, sk["x0"] + 800, y)
print("after drag pos", ip.get("time-pos"), "mouse", mp_())
print(open(str(data / "logs" / "wt-player.log"), encoding="utf-8").read()[-1800:])
ip.cmd("quit")
