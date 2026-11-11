"""Exploration 2: real anime, MOUSE driven through real window messages, controls found by wt-player's own hit list."""
import sys, time, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.realplay.session import Site
from tests.realplay.rp import Run
from tests.mpvui.driver import sync_config

sync_config()
anilist = int(sys.argv[1]) if len(sys.argv) > 1 else 154587
site = Site("rp-anime2")
try:
    t0 = time.time()
    jid, pipe = site.play_anime(anilist, 1, "sub")
    print("pipe after", round(time.time() - t0, 1), "s")
    r = Run(pipe)
    ip, w = r.ipc, r.win
    ip.wait("duration", lambda v: v is not None, 90)
    print("duration known after", round(time.time() - t0, 1), "s; pos", ip.get("time-pos"))
    time.sleep(2)
    def st(label):
        print(f"{label:22s} pause={ip.get('pause')} pos={ip.get('time-pos'):.1f} vol={ip.get('volume')} mute={ip.get('mute')} speed={ip.get('speed')} sid={ip.get('sid')} aid={ip.get('aid')} fs={ip.get('fullscreen')} ontop={ip.get('ontop')}")
    hits = r.hits()
    print("controls:", {k: (v["x0"], v["y0"]) for k, v in hits.items()})
    st("start")
    for hid in ("play", "play", "fwd10", "back10"):
        r.click_id(hid); time.sleep(1.0); st("click " + hid)
    # seek bar click at 70 %
    h = r.hits()["seek"]
    x = h["x0"] + (h["x1"] - h["x0"]) * 0.7
    y = (h["y0"] + h["y1"]) / 2
    w.click(x, y); time.sleep(2.0); st("seekbar 70%")
    print("   duration", ip.get("duration"), "expected ~", ip.get("duration") * 0.7)
    h = r.hits()["seek"]
    w.drag(h["x0"] + (h["x1"] - h["x0"]) * 0.3, y, h["x0"] + (h["x1"] - h["x0"]) * 0.5, y); time.sleep(2.0); st("drag 30->50%")
    r.click_id("mute"); time.sleep(0.5); st("click mute"); r.click_id("mute"); time.sleep(0.5); st("click mute")
    # volume slider: hover icon, then click slider at 50 %
    hh = r.hits()
    vs = hh["vol-slider"]
    w.move((hh["mute"]["x0"] + hh["mute"]["x1"]) / 2, (hh["mute"]["y0"] + hh["mute"]["y1"]) / 2); time.sleep(1.0)
    vs = r.hits(wake=False)["vol-slider"]
    w.click(vs["x0"] + (vs["x1"] - vs["x0"]) * 0.4, (vs["y0"] + vs["y1"]) / 2); time.sleep(0.6); st("vol slider 40%")
    # speed menu
    r.click_id("speed"); time.sleep(0.8)
    mh = r.hits(wake=False)
    print("menu items:", [(k, v.get("label")) for k, v in mh.items() if k.startswith("menu")])
    for k, v in mh.items():
        if v.get("label") == "1.5x":
            w.click((v["x0"] + v["x1"]) / 2, (v["y0"] + v["y1"]) / 2); break
    time.sleep(0.8); st("speed menu 1.5x")
    w.key("BS"); time.sleep(0.4)
    # audio menu
    r.click_id("audio"); time.sleep(0.8)
    mh = r.hits(wake=False)
    print("audio items:", [(k, v.get("label")) for k, v in mh.items() if k.startswith("menu")])
    for k, v in mh.items():
        if v.get("label") and v["label"].startswith("English"):
            w.click((v["x0"] + v["x1"]) / 2, (v["y0"] + v["y1"]) / 2); break
    time.sleep(1.0); st("audio menu English")
    w.key("ESC"); time.sleep(0.5)
    # subtitles menu
    r.click_id("subs"); time.sleep(0.8)
    mh = r.hits(wake=False)
    print("sub items:", [(k, v.get("label")) for k, v in mh.items() if k.startswith("menu")])
    for k, v in mh.items():
        if v.get("label") == "Off":
            w.click((v["x0"] + v["x1"]) / 2, (v["y0"] + v["y1"]) / 2); break
    time.sleep(0.8); st("subs menu Off")
    w.key("ESC"); time.sleep(0.5)
    # settings, then picture > zoom
    r.click_id("settings"); time.sleep(0.8)
    mh = r.hits(wake=False)
    print("settings:", [(k, v.get("label")) for k, v in mh.items() if k.startswith("menu")])
    w.key("ESC"); time.sleep(0.5)
    r.click_id("fs"); time.sleep(1.5); st("fullscreen btn")
    r.click_id("fs"); time.sleep(1.5); st("fullscreen btn")
    # next episode
    print("has next:", "next" in r.hits(), "prev:", "prev" in r.hits(), "episodes:", "episodes" in r.hits())
    print("user-data", ip.get("user-data"))
    print("---- errors", r.errors())
    ip.cmd("quit")
    time.sleep(1)
    print(site.logfile.read_text("utf-8")[-6000:] if site.logfile.exists() else "NO LOG FILE")
finally:
    time.sleep(2)
    site.close()
