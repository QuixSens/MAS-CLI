"""Exploration: a local file in a real window driven by real window messages. Prints what happened."""
import os, subprocess, sys, time, uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.realplay.rp import Run, Win, Ipc
from tests.mpvui.driver import sync_config, MPV, ROOT

sync_config()
media = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "tests/media/lantern-s1e1.mp4")
pipe = rf"\\.\pipe\rp-{uuid.uuid4().hex[:8]}"
data = ROOT / "tmp" / "rp-data"
data.mkdir(parents=True, exist_ok=True)
env = {**os.environ, "WATCHTRACKER_DATA_DIR": str(data), "WATCHTRACKER_AUTOSTART": "0", "WATCHTRACKER_SPOOL_DIR": str(data / "spool")}
p = subprocess.Popen([str(MPV), "--idle=no", f"--input-ipc-server={pipe}", "--geometry=+60+60", "--autofit=1280x720", "--keep-open=no",
                      "--no-terminal", "--", media], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
r = Run(pipe, pid=p.pid)
ip, w = r.ipc, r.win
ip.wait("duration", lambda v: v is not None, 30); time.sleep(1.0)
W, H = r.size()
print("window", W, H, "client", w.client_size(), "dur", ip.get("duration"))

def state(label):
    print(f"{label:28s} pause={ip.get('pause')} pos={ip.get('time-pos')} vol={ip.get('volume')} mute={ip.get('mute')} speed={ip.get('speed')} fs={ip.get('fullscreen')} sid={ip.get('sid')} aid={ip.get('aid')}")

state("start")
w.move(W // 2, H // 2); time.sleep(0.5)
w.key("SPACE"); time.sleep(0.4); state("after SPACE")
w.key("SPACE"); time.sleep(0.4); state("after SPACE")
w.key("RIGHT"); time.sleep(0.6); state("after RIGHT")
w.key("m"); time.sleep(0.3); state("after m")
w.key("m"); time.sleep(0.3); state("after m")
w.click(W // 2, H // 2 - 100); time.sleep(0.5); state("click picture")
w.click(W // 2, H // 2 - 100); time.sleep(0.5); state("click picture")
# bar buttons: ctrl_y = H - 42k ; k = clamp(H/760,0.9,2.8)
k = max(0.9, min(2.8, H / 760))
gut = max(16 * k, min(36 * k, W * 0.03))
box = 44 * k
cy = H - 42 * k
x = gut + box / 2 - 6 * k
w.move(W // 2, H - 100); time.sleep(0.6)
w.click(x, cy); time.sleep(0.4); state("click play btn")
w.click(x, cy); time.sleep(0.4); state("click play btn")
w.click(x + box * 2, cy); time.sleep(0.6); state("click +10")
w.click(x + box, cy); time.sleep(0.6); state("click -10")
fsx = W - gut + 2 * k - box / 2
w.click(fsx, cy); time.sleep(1.0); state("click fullscreen")
W2, H2 = r.size(); print("size now", W2, H2)
w.key("f"); time.sleep(1.0); state("key f")
print("\n".join(r.ipc.logs[-40:]))
print("ERRORS:", r.errors())
ip.cmd("quit")
