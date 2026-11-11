import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2])); sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from tests.realplay.run_matrix import Local
from tests.realplay import media as M
from tests.mpvui.driver import sync_config
sync_config()
a = Local("rp-fs", M.movie())
a.run.ipc.set("fullscreen", True); time.sleep(2)
print("saved:", (a.data / "mpv" / "wt-player.json").read_text("utf-8")[-200:])
a.quit()
b = Local("rp-fs", M.movie(), env=a.env, place=False)
for i in range(4):
    print("fs", b.run.ipc.get("fullscreen")); time.sleep(0.7)
print("\n".join(l[40:] for l in b.logfile.read_text("utf-8").splitlines() if "fullscreen" in l)[-600:])
b.run.ipc.set("fullscreen", False)
b.quit()
