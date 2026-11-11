import sys, time, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.realplay.session import Site
from tests.realplay.rp import Run, list_pipes
from tests.mpvui.driver import sync_config
sync_config()
site = Site("rp-prev")
try:
    jid, pipe = site.play_anime(154587, 2, "sub")
    r = Run(pipe); r.ipc.wait("duration", lambda v: v is not None, 120); r.win.place(); time.sleep(3)
    r.ipc.set("pause", True); r.ipc.cmd("seek", 4, "absolute+exact"); time.sleep(1)
    before = set(list_pipes("anime-sh-"))
    r.hits(); r.click_id("prev")
    print("clicked prev; user-data:", r.ipc.get("user-data"))
    t0 = time.time(); seen = 0
    while time.time() - t0 < 40:
        new = [p for p in list_pipes("anime-sh-") if p not in before]
        j = site.job(jid)
        for e in j["events"][seen:]:
            print(round(time.time() - t0), e["kind"], {k: v for k, v in e.items() if k in ("message", "episode", "host", "code")})
        seen = len(j["events"])
        if new:
            print("new pipe after", round(time.time() - t0), "s"); break
        time.sleep(2)
    print("job state", site.job(jid)["state"], site.job(jid)["message"])
finally:
    site.close()
