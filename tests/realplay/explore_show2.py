import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2])); sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from tests.realplay import run_matrix as R, media as M
from tests.helpers import TrackerEnv
from tests.mpvui.driver import sync_config
sync_config()
env = TrackerEnv("rp-show2"); rows = []
R.per_show_check(env, M.movie(), rows)
for r in rows: print(r["status"], r["control"], r["detail"][:300])
print("\n".join(l[40:] for l in (env.dir / "logs" / "wt-player.log").read_text("utf-8").splitlines() if "speed" in l or "warn" in l)[-1200:])
