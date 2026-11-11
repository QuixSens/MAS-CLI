import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2])); sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from tests.realplay.run_matrix import Local
from tests.realplay import media as M
from tests.mpvui.driver import sync_config
sync_config()
loc = Local("rp-dbl", M.movie())
ip, w = loc.run.ipc, loc.run.win
W, H = loc.run.size()
ip.set("pause", False); time.sleep(0.5)
print("before: pause", ip.get("pause"), "fs", ip.get("fullscreen"))
w.double_click(W // 2, int(H * 0.35)); time.sleep(1.5)
print("after:  pause", ip.get("pause"), "fs", ip.get("fullscreen"))
ip.set("fullscreen", False)
log = loc.logfile.read_text("utf-8").splitlines()
print("\n".join(l[40:] for l in log if "mouse" in l or "dbl" in l)[-900:])
loc.quit()
