import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2])); sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from tests.realplay.run_matrix import Local, identity_arg
from tests.realplay import media as M
from tests.mpvui.driver import sync_config
sync_config()
loc = Local("rp-show", M.movie(), extra=[identity_arg(src="test", anilist=777001, title="Persistence Show", episode=1, episodes=12, last=12)])
ip = loc.run.ipc
time.sleep(1.5)
print("opts", ip.get("options/script-opts"))
ip.set("speed", 1.25); time.sleep(2)
print("speed", ip.get("speed"))
f = loc.data / "mpv" / "wt-player.json"
print(f.read_text("utf-8")[:600] if f.exists() else "no file")
print("\n".join(l[40:] for l in loc.logfile.read_text("utf-8").splitlines() if "warn" in l or "error" in l or "speed" in l)[-800:])
loc.quit()
