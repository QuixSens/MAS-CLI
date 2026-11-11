"""Exploration: real anime (Frieren ep 1) in a real window, controls driven by real window messages."""
import sys, time, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.realplay.session import Site
from tests.realplay.rp import Run
from tests.mpvui.driver import sync_config

sync_config()
anilist = int(sys.argv[1]) if len(sys.argv) > 1 else 154587
ep = int(sys.argv[2]) if len(sys.argv) > 2 else 1
audio = sys.argv[3] if len(sys.argv) > 3 else "sub"
site = Site("rp-anime")
try:
    jid, pipe = site.play_anime(anilist, ep, audio)
    print("job", jid, pipe)
    r = Run(pipe)
    ip, w = r.ipc, r.win
    ip.wait("duration", lambda v: v is not None, 90)
    time.sleep(3)
    W, H = r.size()
    print("window", W, H)
    print("path", (ip.get("path") or "")[:60], "format", ip.get("file-format"), "dur", ip.get("duration"), "seekable", ip.get("seekable"), "partially", ip.get("partially-seekable"))
    print("chapters", ip.get("chapter-list"))
    for t in ip.get("track-list") or []:
        print("track", {k: t.get(k) for k in ("id", "type", "lang", "title", "codec", "external", "selected", "default", "demux-channel-count")})
    print("af", ip.get("af"), "audio-params", ip.get("audio-params"))
    def state(label):
        print(f"{label:24s} pause={ip.get('pause')} pos={ip.get('time-pos')} vol={ip.get('volume')} mute={ip.get('mute')} speed={ip.get('speed')} sid={ip.get('sid')} aid={ip.get('aid')} seeking={ip.get('seeking')}")
    state("start")
    w.move(W // 2, H // 2); time.sleep(0.3)
    w.key("SPACE"); time.sleep(0.5); state("SPACE")
    w.key("SPACE"); time.sleep(0.5); state("SPACE")
    w.key("RIGHT"); time.sleep(1.5); state("RIGHT (+5)")
    w.key("LEFT"); time.sleep(1.5); state("LEFT (-5)")
    w.key("l"); time.sleep(2.0); state("L (+10)")
    w.key("j"); time.sleep(2.0); state("J (-10)")
    w.key("]"); time.sleep(0.5); state("] speed up")
    w.key("BS"); time.sleep(0.5); state("backspace")
    w.key("m"); time.sleep(0.4); state("m"); w.key("m")
    w.key("UP"); time.sleep(0.4); state("UP"); w.key("DOWN")
    w.key("c"); time.sleep(0.6); state("c (subs)")
    w.key("c"); time.sleep(0.6); state("c (subs)")
    w.key("a"); time.sleep(0.6); state("a (audio)")
    w.key("z"); time.sleep(0.4); print("sub-delay", ip.get("sub-delay"))
    w.key("e"); time.sleep(0.6); print("af", ip.get("af"))
    w.key("e"); time.sleep(0.6); print("af", ip.get("af"))
    w.key("i"); time.sleep(0.8)
    time.sleep(1)
    print("---- errors", r.errors())
    print("\n".join(l for l in ip.logs if "[wt_player]" in l or "[watchtracker]" in l)[-3000:])
    ip.cmd("quit")
finally:
    time.sleep(2)
    site.close()
